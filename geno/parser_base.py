"""
Geno Parser — Base class
=========================

Contains the ParserBase class with __init__, helper methods, class constants,
and the ParseError/ParseErrors exception classes.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable, Collection, Sequence
from typing import TYPE_CHECKING, TypeVar

from .ast_nodes import BinaryOp, NextArm, StringLiteral
from .builtin_registry import VALID_EFFECTS
from .diagnostics import ErrorCode, Fix, TextEdit, insert_fix, replace_fix
from .lexer import _NUMBER_RE, Lexer, LexerError, string_literal_end
from .misspellings import misspelled_keyword
from .runtime_report import CLAUSE_TEXT_LIMIT, truncate_display
from .tokens import (
    BYTE_ORDER_MARK,
    KEYWORDS,
    SourceLocation,
    Token,
    TokenType,
    token_type_to_str,
)

if TYPE_CHECKING:
    from .ast_nodes import (
        Expression,
        FunctionDef,
        InferredType,
        MatchArm,
        MatchExpr,
        Parameter,
        Pattern,
        Statement,
        TuplePattern,
        TypeAnnotation,
    )


# A whitespace run that contains a line break.
_LINE_BREAK_RUN = re.compile(r"\s*\n\s*")


def skip_annotations(tokens: Sequence[Token], index: int) -> int:
    """The index of the first token after the annotations at *index*."""
    last = len(tokens) - 1
    while index < last and tokens[index].type is TokenType.AT:
        index = min(index + 2, last)  # `@` and the annotation's name
        depth = 0
        while index < last:
            if tokens[index].type is TokenType.LPAREN:
                depth += 1
            elif tokens[index].type is TokenType.RPAREN:
                depth -= 1
            elif depth == 0:
                break
            index += 1
    return index


def contract_clause_text(raw: str) -> str | None:
    """The text a contract failure quotes for a clause written as *raw*.

    *raw* runs from the end of the ``requires``/``ensures`` keyword to the
    first token after the condition (proposal 0018, section 6). The text is
    put on one line (see ``code_on_one_line``), and one longer than
    ``CLAUSE_TEXT_LIMIT`` code points is cut with ``...``. ``None`` when
    nothing is left.
    """
    text = code_on_one_line(raw)
    if not text:
        return None
    return truncate_display(text, CLAUSE_TEXT_LIMIT)


def code_on_one_line(raw: str, show_string: Callable[[str], str] = str) -> str:
    """The code *raw* on one line, without its comments.

    Comments outside string literals are removed (a removed comment counts as
    a line break, so ``a/* c */b`` keeps its two tokens apart), every
    whitespace run that contains a line break becomes one space, and the
    result is trimmed. *show_string* rewrites each string literal first.
    """
    parts: list[str] = []
    index = 0
    length = len(raw)
    while index < length:
        if raw.startswith('"""', index):
            end = raw.find('"""', index + 3)
            end = length if end == -1 else end + 3
            parts.append(show_string(raw[index:end]))
            index = end
        elif raw[index] == '"':
            end = string_literal_end(raw, index)
            parts.append(show_string(raw[index:end]))
            index = end
        elif raw.startswith("//", index):
            end = raw.find("\n", index)
            index = length if end == -1 else end
            parts.append("\n")
        elif raw.startswith("/*", index):
            end = raw.find("*/", index + 2)
            index = length if end == -1 else end + 2
            parts.append("\n")
        else:
            # Plain code up to the next possible string or comment start;
            # a lone '/' (division) is taken one character at a time.
            end = index + 1
            while end < length and raw[end] not in '"/':
                end += 1
            parts.append(raw[index:end])
            index = end
    return _LINE_BREAK_RUN.sub(" ", "".join(parts)).strip()


class ParseError(Exception):
    """Exception raised for parsing errors."""

    def __init__(
        self, message: str, location: SourceLocation, error_code=None, fixes=()
    ):
        self.message = message
        self.location = location
        self.error_code = error_code
        # Edits that resolve the error, when the correction is unambiguous
        # (geno.diagnostics.Fix).
        self.fixes = tuple(fixes)
        self.partial_program: object | None = (
            None  # Set by parse_program for LSP recovery
        )
        super().__init__(f"{location}: {message}")


class ParseErrors(Exception):
    """Exception containing multiple parse errors.

    Those of a project hold the lexer errors of its files too.
    """

    def __init__(self, errors: Sequence[ParseError | LexerError]):
        self.errors = list(errors)
        self.partial_program: object | None = (
            None  # Set by parse_program for LSP recovery
        )
        messages = [str(e) for e in errors]
        super().__init__("\n".join(messages))

    def __str__(self) -> str:
        return "\n".join(str(e) for e in self.errors)


SYNTAX_ERRORS = (LexerError, ParseError, ParseErrors)


def raise_syntax_errors(
    found: Sequence[LexerError | ParseError | ParseErrors],
) -> None:
    """Raise what the files of a program have wrong, if anything, as one error.

    ``found`` holds what the parse of each broken file raised.
    """
    if len(found) == 1:
        raise found[0]
    errors: list[ParseError | LexerError] = []
    for error in found:
        errors.extend(error.errors if isinstance(error, ParseErrors) else [error])
    if errors:
        raise ParseErrors(errors)


T = TypeVar("T")


# Geno 0.6 removed exceptions (proposal 0009). The keywords stay reserved so
# that 0.5 code gets one error naming the replacement instead of a cascade.
REMOVED_THROW = (
    "'throw' was removed in Geno 0.6. Return Err(...) from a function that "
    'returns Result, or call panic("...") for a bug'
)
REMOVED_TRY = (
    "'try'/'catch' was removed in Geno 0.6. Call a function that returns "
    "Result and handle Err with match, or pass it on with ?"
)
REMOVED_THROW_EFFECT = (
    "The 'throw' effect was removed in Geno 0.6; delete it from the effect list"
)


# The keyword that must follow an `if` condition, a loop header or the value
# a `match` examines.
_CLAUSE_KEYWORDS = {
    TokenType.THEN: "then",
    TokenType.DO: "do",
    TokenType.WITH: "with",
}

# What follows a name, and not the keyword that `type` or `test` is.
_AFTER_NAME = frozenset(
    {
        TokenType.ARROW,
        TokenType.ASSIGN,
        TokenType.COLON,
        TokenType.COMMA,
        TokenType.DOT,
        TokenType.EQ,
        TokenType.NEQ,
        TokenType.LT,
        TokenType.GT,
        TokenType.LTE,
        TokenType.GTE,
        TokenType.PLUS,
        TokenType.MINUS,
        TokenType.STAR,
        TokenType.SLASH,
        TokenType.LPAREN,
        TokenType.RPAREN,
        TokenType.LBRACKET,
        TokenType.RBRACKET,
        TokenType.RBRACE,
        TokenType.IN,
        TokenType.THEN,
        TokenType.DO,
        TokenType.WITH,
        TokenType.EOF,
    }
)

# A definition does not start on the line of these, right after them.
_BEFORE_NO_DEFINITION = frozenset(
    {
        TokenType.DOT,
        TokenType.COMMA,
        TokenType.LPAREN,
        TokenType.LBRACKET,
        TokenType.LBRACE,
        TokenType.ASSIGN,
        TokenType.ARROW,
        TokenType.COLON,
        TokenType.BAR,
        TokenType.EQ,
        TokenType.PLUS,
        TokenType.MINUS,
        TokenType.LET,
        TokenType.VAR,
        TokenType.FOR,
        TokenType.RETURN,
    }
)

# A name close to a reserved word, for the message that refuses the word.
_OTHER_NAMES = {
    "type": "kind",
    "end": "stop",
    "test": "check",
    "example": "sample",
    "ref": "link",
    "in": "source",
    "with": "other",
    "match": "found",
    "import": "imported",
    "export": "exported",
    "where": "place",
    "func": "callback",
    "fn": "callback",
    "trait": "feature",
    "do": "action",
}

# The words that name a block after `end`.
_BLOCK_KEYWORDS = frozenset(
    {
        TokenType.FUNC,
        TokenType.IF,
        TokenType.FOR,
        TokenType.WHILE,
        TokenType.MATCH,
        TokenType.TRAIT,
        TokenType.IMPL,
        TokenType.TEST,
    }
)

# The blocks that hold no other block of their kind.
_DECLARATION_KEYWORDS = (
    TokenType.FUNC,
    TokenType.TEST,
    TokenType.IMPL,
    TokenType.TRAIT,
)

# Tokens that start a value and cannot continue the expression before them.
_VALUE_STARTS = frozenset(
    {
        TokenType.INTEGER,
        TokenType.FLOAT,
        TokenType.STRING,
        TokenType.FSTRING,
        TokenType.IDENTIFIER,
        TokenType.TYPE_IDENTIFIER,
        TokenType.TRUE,
        TokenType.FALSE,
    }
)

# How many tokens `_line_reaches` looks at, unless told otherwise.
_LINE_SEARCH_LIMIT = 200

# Tokens that can follow a statement on its line.
_STATEMENT_ENDS = frozenset(
    {
        TokenType.END,
        TokenType.ELSE,
        TokenType.BAR,
        TokenType.RBRACE,
        TokenType.SEMICOLON,
        TokenType.EOF,
    }
)

# Operators that take a `+ 1` written after their right operand into it.
_LOOSER_THAN_PLUS = frozenset(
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
        TokenType.AND,
        TokenType.OR,
        TokenType.NOT,
        TokenType.PIPE,
        TokenType.AWAIT,
    }
)

# Tokens that no pattern, and no plain expression outside brackets, contains.
_STATEMENT_TOKENS = frozenset(
    {
        TokenType.LET,
        TokenType.VAR,
        TokenType.ASSIGN,
        TokenType.RETURN,
        TokenType.WHILE,
        TokenType.FOR,
        TokenType.MATCH,
        TokenType.FN,
        TokenType.THEN,
        TokenType.ELSE,
        TokenType.DO,
        TokenType.END,
        TokenType.SEMICOLON,
    }
)

# Words other languages declare a function with.
_FOREIGN_FUNCTION_WORDS = frozenset({"def", "function", "fun", "fn", "fnc", "proc"})

# Other languages' names for Geno's built-in types, lowercase as they write
# them. Only names that are never a Geno type.
_FOREIGN_TYPE_NAMES = {
    "int": "Int",
    "integer": "Int",
    "i32": "Int",
    "i64": "Int",
    "u32": "Int",
    "u64": "Int",
    "usize": "Int",
    "isize": "Int",
    "long": "Int",
    "str": "String",
    "string": "String",
    "char": "String",
    "bool": "Bool",
    "boolean": "Bool",
    "float": "Float",
    "double": "Float",
    "f32": "Float",
    "f64": "Float",
    "void": "Unit",
    "unit": "Unit",
    "list": "List",
    "vec": "Vec",
    "array": "Array",
    "dict": "Map",
    "map": "Map",
    "set": "Set",
    "option": "Option",
    "optional": "Option",
    "result": "Result",
    "bytes": "Bytes",
}


def _python_import_items(tokens: list[Token]) -> list[str] | None:
    """The items of ``import a, b as c`` as Geno writes them.

    Empty for ``*``, the whole module; ``None`` when ``tokens`` are not a list
    that Geno's ``import Module (...)`` can hold.
    """
    if [token.type for token in tokens] == [TokenType.STAR]:
        return []
    items: list[str] = []
    index = 0
    while index < len(tokens):
        name = tokens[index]
        if name.type not in (TokenType.IDENTIFIER, TokenType.TYPE_IDENTIFIER):
            return None
        item = str(name.value)
        index += 1
        if (
            index + 1 < len(tokens)
            and tokens[index].type is TokenType.IDENTIFIER
            and tokens[index].value == "as"
            # An alias keeps the kind of name: a type's is PascalCase.
            and tokens[index + 1].type is name.type
        ):
            item += f" as {tokens[index + 1].value}"
            index += 2
        items.append(item)
        if index == len(tokens):
            return items
        if tokens[index].type is not TokenType.COMMA:
            return None
        index += 1
    return None


class ParserBase:
    """
    Base class for the Geno parser.

    Provides token navigation helpers, error handling, and recovery logic.
    """

    # Token types that mark recovery points (start of new definitions/statements)
    RECOVERY_TOKENS = {
        TokenType.FUNC,
        TokenType.TYPE,
        TokenType.IMPORT,
        TokenType.TRAIT,
        TokenType.IMPL,
        TokenType.TEST,
        TokenType.END,
        TokenType.EOF,
    }

    MAX_NESTING_DEPTH = 50
    _INFIX_PRECEDENCE = {
        TokenType.EQ: 1,
        TokenType.NEQ: 1,
        TokenType.LT: 1,
        TokenType.GT: 1,
        TokenType.LTE: 1,
        TokenType.GTE: 1,
        TokenType.IN: 1,
        TokenType.CARET: 2,
        TokenType.AMPERSAND: 3,
        TokenType.LSHIFT: 4,
        TokenType.RSHIFT: 4,
        TokenType.PLUS: 5,
        TokenType.MINUS: 5,
        TokenType.STAR: 6,
        TokenType.SLASH: 6,
        TokenType.PERCENT: 6,
        TokenType.DOUBLESTAR: 7,
    }
    _INFIX_OPERATOR_TEXT = {
        TokenType.EQ: "==",
        TokenType.NEQ: "!=",
        TokenType.LT: "<",
        TokenType.GT: ">",
        TokenType.LTE: "<=",
        TokenType.GTE: ">=",
        TokenType.IN: "in",
        TokenType.CARET: "^",
        TokenType.AMPERSAND: "&",
        TokenType.LSHIFT: "<<",
        TokenType.RSHIFT: ">>",
        TokenType.PLUS: "+",
        TokenType.MINUS: "-",
        TokenType.STAR: "*",
        TokenType.SLASH: "/",
        TokenType.PERCENT: "%",
        TokenType.DOUBLESTAR: "**",
    }
    _COMPARISON_TOKENS = frozenset(
        {
            TokenType.EQ,
            TokenType.NEQ,
            TokenType.LT,
            TokenType.GT,
            TokenType.LTE,
            TokenType.GTE,
            TokenType.IN,
        }
    )
    _RIGHT_ASSOCIATIVE_TOKENS = frozenset({TokenType.DOUBLESTAR})
    # `x += v` is these operators written directly before `=`.
    _COMPOUND_ASSIGN_OPERATORS = {
        TokenType.PLUS: "+",
        TokenType.MINUS: "-",
        TokenType.STAR: "*",
        TokenType.SLASH: "/",
        TokenType.PERCENT: "%",
    }
    _LOGICAL_PRECEDENCE = {
        TokenType.OR: 1,
        TokenType.AND: 2,
    }
    _LOGICAL_OPERATOR_TEXT = {
        TokenType.OR: "or",
        TokenType.AND: "and",
    }

    def __init__(self, tokens: list[Token], source: str | None = None):
        """
        Initialize the parser.

        Args:
            tokens: List of tokens from the lexer (must end with EOF)
            source: The text the tokens came from, when known; some errors
                then carry a fix placed relative to it
        """
        self._source_lines = (
            source.removeprefix(BYTE_ORDER_MARK).split("\n")
            if source is not None
            else None
        )
        self.tokens = tokens
        self._tokens_len = len(tokens)
        self.pos = 0
        self._eof_token = tokens[-1]
        self._current_token = tokens[0]
        self._current_type = self._current_token.type
        self.errors: list[ParseError] = []
        self._panic_mode = False
        self._nesting_depth = 0
        # The token index of each `if`, `while`, `for` and `match` statement
        # being parsed, outermost first.
        self._open_blocks: list[int] = []
        # The token index where the latest expression statement starts.
        self._expression_statement = -1
        # The index of every `func`, `test`, `impl` and `trait` token, once a
        # missing `end` asks for them.
        self._declarations: dict[TokenType, list[int]] | None = None
        # Whether the `{` at a token index opens a map literal.
        self._map_literals: dict[int, bool] = {}
        # Tuple bindings need names stable under formatting and distinct from
        # user identifiers. F-string text includes nested interpolation names.
        self._synthetic_names = [0]
        self._loop_binding_reserved: set[str] = {
            token.value for token in tokens if token.type is TokenType.IDENTIFIER
        }
        for token in tokens:
            if token.type is TokenType.FSTRING:
                self._loop_binding_reserved.update(
                    re.findall(r"\b_geno_item_\d+\b", token.value[0])
                )
        # Inside a trait or impl, the type a method's untyped `self` has:
        # `Self` in a trait, the implementing type in an impl.
        self._self_type: str | None = None
        # Inside a test block, where a statement may be an `assert`.
        self._in_test_block = False
        # While the type of a lambda parameter is parsed.
        self._in_lambda_params = False
        # Where an impl writes that type; a trait's `Self` is written nowhere.
        self._self_type_location: SourceLocation | None = None
        # "Needs a return type" errors, with the annotation that stands in for
        # the missing type, to receive a fix once the program is parsed.
        self._missing_return_types: list[tuple[ParseError, InferredType]] = []

    def _current(self) -> Token:
        """Get the current token."""
        return self._current_token

    def _peek(self, offset: int = 0) -> Token:
        """Look ahead at a token without consuming it."""
        pos = self.pos + offset
        tokens = self.tokens
        if pos >= self._tokens_len:
            return self._eof_token
        return tokens[pos]

    def _advance(self) -> Token:
        """Consume and return the current token."""
        token = self._current_token
        pos = self.pos
        if pos < self._tokens_len - 1:  # Don't advance past EOF
            pos += 1
            self.pos = pos
            next_token = self.tokens[pos]
            self._current_token = next_token
            self._current_type = next_token.type
        return token

    def _check(self, *types: TokenType) -> bool:
        """Check if current token matches any of the given types."""
        current_type = self._current_type
        if len(types) == 1:
            return current_type is types[0]
        if len(types) == 2:
            return current_type is types[0] or current_type is types[1]
        if len(types) == 3:
            return (
                current_type is types[0]
                or current_type is types[1]
                or current_type is types[2]
            )
        return current_type in types

    def _match(self, *types: TokenType) -> Token | None:
        """Consume token if it matches, return it or None."""
        token = self._current_token
        current_type = self._current_type
        if len(types) == 1:
            matches = current_type is types[0]
        elif len(types) == 2:
            matches = current_type is types[0] or current_type is types[1]
        elif len(types) == 3:
            matches = (
                current_type is types[0]
                or current_type is types[1]
                or current_type is types[2]
            )
        else:
            matches = current_type in types
        if matches:
            pos = self.pos
            if pos < self._tokens_len - 1:
                pos += 1
                self.pos = pos
                next_token = self.tokens[pos]
                self._current_token = next_token
                self._current_type = next_token.type
            return token
        return None

    def _expect(self, token_type: TokenType, message: str | None = None) -> Token:
        """Consume token of expected type or raise error."""
        if self._check(token_type):
            return self._advance()
        if message is None:
            message = f"Expected {token_type_to_str(token_type)}, got {token_type_to_str(self._current().type)}"
        if token_type is TokenType.IDENTIFIER:
            self._reject_reserved_name()
        elif self._current_type is TokenType.IDENTIFIER and (
            # The line below `for x in xs` may well start with a `dp`.
            token_type not in _CLAUSE_KEYWORDS
            or self._current().location.line == self.tokens[self.pos - 1].location.line
        ):
            self._reject_misspelled_keyword(
                self.pos, (token_type_to_str(token_type).strip("'"),)
            )
        if token_type is TokenType.RBRACKET:
            self._reject_misspelled_return()
        fixes: tuple[Fix, ...] = ()
        location = self._current().location
        keyword = _CLAUSE_KEYWORDS.get(token_type)
        if keyword is not None and self._current_type is TokenType.LBRACE:
            # `if c {` / `while c {` (C, JavaScript, Rust, Go).
            raise ParseError(
                f"Geno blocks have no braces: write '{keyword}' here, and close "
                "the block with 'end' and its keyword, as in 'end if'",
                location,
                ErrorCode.PARSE_EXPECTED_TOKEN,
                (replace_fix(location, "{", keyword, f"Change '{{' to '{keyword}'"),),
            )
        if keyword is not None and self._ends_line_with_colon():
            # Python's `if c:` / `for x in xs:`.
            fixes = (
                replace_fix(location, ":", f" {keyword}", f"Change ':' to '{keyword}'"),
            )
        elif (
            keyword is not None
            and self.pos > 0
            and self._current().location.line > self.tokens[self.pos - 1].location.line
        ):
            # `if c` / `while c` / `for x in xs` missing its `then` or `do`:
            # reported where it belongs, right after the last token.
            end = self._token_source_end(self.tokens[self.pos - 1])
            if end is not None:
                fixes = (insert_fix(f"Add '{keyword}'", [(end, f" {keyword}")]),)
                location = end
        raise ParseError(
            message,
            location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            fixes,
        )

    def _compound_assign_operator(self) -> str | None:
        """The operator of a compound assignment (``+=``) at the current token.

        The lexer reads ``+=`` as ``+`` then ``=``; written with nothing
        between them they are one compound assignment operator.
        """
        operator = self._COMPOUND_ASSIGN_OPERATORS.get(self._current_type)
        if operator is None:
            return None
        current = self._current().location
        following = self._peek(1)
        if (
            following.type is TokenType.ASSIGN
            and following.location.line == current.line
            and following.location.column == current.column + 1
        ):
            return operator
        return None

    def _ends_line_with_colon(self) -> bool:
        """The current token is a ``:`` that ends its line, as in Python."""
        current = self._current()
        following = self._peek(1)
        return current.type is TokenType.COLON and (
            following.type is TokenType.EOF
            or following.location.line > current.location.line
        )

    def _reject_trailing_colon(self, keyword: str) -> None:
        """``else:`` is Python; Geno's ``else`` ends the line on its own."""
        if self._ends_line_with_colon():
            raise ParseError(
                f"Geno writes '{keyword}' with no ':'",
                self._current().location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(self._current().location, ":", "", "Remove ':'"),),
            )

    def _reject_brace_around_else(self) -> None:
        """``} else {``: the branches of an ``if`` need no braces around ``else``.

        The ``else`` may also be on a line after the ``}``.
        """
        current = self._current()
        following = self._peek(1)
        if not (current.type is TokenType.RBRACE and following.type is TokenType.ELSE):
            return
        start = current.location
        end = following.location
        if self._contains_comment(start, end):
            end = self._token_end(current)
        raise ParseError(
            "Geno blocks have no braces: 'else' alone ends the first branch",
            start,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            (
                Fix(
                    "Remove '}'",
                    (TextEdit(start.line, start.column, end.line, end.column, ""),),
                ),
            ),
        )

    def _reject_brace_after_else(self, else_token: Token) -> None:
        """``else {``, or ``else`` with the ``{`` on a line after it."""
        current = self._current()
        if current.type is not TokenType.LBRACE:
            return
        if (
            current.location.line != else_token.location.line
            and self._map_literal_follows()
        ):
            return
        start = SourceLocation(
            else_token.location.line,
            else_token.location.column + 4,
            else_token.location.filename,
        )
        if self._contains_comment(start, current.location):
            start = current.location
        raise ParseError(
            "Geno blocks have no braces: the branch follows 'else' on its own lines",
            current.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            (
                Fix(
                    "Remove '{'",
                    (
                        TextEdit(
                            start.line,
                            start.column,
                            current.location.line,
                            current.location.column + 1,
                            "",
                        ),
                    ),
                ),
            ),
        )

    def _map_literal_follows(self) -> bool:
        """Whether the current ``{`` opens a map literal rather than a block."""
        start = self.pos
        known = self._map_literals.get(start)
        if known is not None:
            return known
        try:
            self._parse_expression()
            known = True
        except ParseError:
            known = False
        finally:
            self._restore_postfix_position(start)
        # The literal is parsed again, and may hold others: without the answers
        # each level of nesting would double the work.
        self._map_literals[start] = known
        return known

    def _reject_reserved_name(self) -> None:
        """``let type = 1``, ``func test(...)``: a reserved word used as a name.

        What follows tells it from a keyword whose place this is not.
        """
        current = self._current()
        word = current.value
        if not isinstance(word, str) or KEYWORDS.get(word) is not current.type:
            return
        line = current.location.line
        following = self._peek(1)
        if (self.pos > 0 and self.tokens[self.pos - 1].location.line != line) or (
            following.location.line == line and following.type not in _AFTER_NAME
        ):
            return
        self._advance()  # Recovery would restart at the word, as a definition.
        raise ParseError(
            f"'{word}' is a reserved word and cannot be a name. Use another one, "
            f"such as '{_OTHER_NAMES.get(word, word + '_value')}'",
            current.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
        )

    def _reject_misspelled_keyword(
        self, index: int, keywords: Collection[str], *, certain: bool = False
    ) -> None:
        """``retrun x``, ``fucn main()``: the token at ``index`` misspells one
        of ``keywords``, which could stand there.

        With ``certain`` the code after it leaves no other reading, and a
        changed letter gets the fix too.
        """
        written = self.tokens[index]
        if written.type not in (TokenType.IDENTIFIER, TokenType.TYPE_IDENTIFIER):
            return
        word = str(written.value)
        best, sure = misspelled_keyword(word, keywords)
        if best is None:
            return
        if self._current_type in _BLOCK_KEYWORDS:
            self._advance()  # Recovery would restart at the `func` of `edn func`.
        raise ParseError(
            f"Unknown keyword '{word}'. Did you mean '{best}'?",
            written.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            (replace_fix(written.location, word, best),) if sure or certain else (),
        )

    def _reject_misspelled_return(self) -> None:
        """``retrun [1, 2]`` and ``retrun []`` read as an index that is wrong."""
        index = self.pos - 1
        line = self.tokens[index].location.line
        while index > 0 and self.tokens[index - 1].location.line == line:
            index -= 1
        if self.tokens[index + 1].type is TokenType.LBRACKET:
            self._reject_misspelled_keyword(index, ("return",))

    def _expect_end(self, keyword: TokenType, opener: int | None = None) -> None:
        """Consume ``end <keyword>``, which closes a block.

        ``opener`` is the index of the token that opened the block, when the
        caller knows it. A bare ``end`` (Ruby, Lua) is an error with a fix that
        names the block, rather than a confusing one about the next line's
        first token.
        """
        word = token_type_to_str(keyword).strip("'")
        if self._current_type is TokenType.RBRACE:
            brace = self._current().location
            self._reject_missing_end(keyword, opener, self.pos)
            raise ParseError(
                f"Geno closes this block with 'end {word}', not '}}'",
                brace,
                ErrorCode.PARSE_EXPECTED_TOKEN,
                (replace_fix(brace, "}", f"end {word}", f"Write 'end {word}'"),),
            )
        end = self._expect(TokenType.END)
        current = self._current()
        if current.location.line == end.location.line and current.type is not (
            TokenType.EOF
        ):
            if current.type is not keyword and current.type in _BLOCK_KEYWORDS:
                self._reject_other_end(keyword, opener, current)
            self._expect(keyword)
            return
        self._reject_missing_end(keyword, opener, self.pos - 1)
        after_end = SourceLocation(
            end.location.line, end.location.column + 3, end.location.filename
        )
        raise ParseError(
            f"Expected '{word}' after 'end': this block closes with 'end {word}'",
            end.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            (insert_fix(f"Write 'end {word}'", [(after_end, f" {word}")]),),
        )

    def _reject_other_end(
        self, keyword: TokenType, opener: int | None, written: Token
    ) -> None:
        """``end <written>`` where the innermost open block is a ``keyword``.

        Either the block is closed with the wrong word (``while ... end for``),
        or its own ``end`` is missing and this one closes a block around it.
        The indentation decides; there is no fix when it does not.
        """
        end = self.pos - 1
        self._reject_missing_end(keyword, opener, end, written.type)
        inner = opener if opener is not None else self._open_declaration(keyword)
        word = token_type_to_str(keyword).strip("'")
        wrong = str(written.value)
        renames = (inner is None or self._lines_up(end, inner)) and not any(
            self.tokens[index].type is written.type and self._lines_up(end, index)
            for index in self._enclosing_blocks(keyword, inner)
        )
        raise ParseError(
            f"This block closes with 'end {word}', not 'end {wrong}'",
            written.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            (replace_fix(written.location, wrong, word),) if renames else (),
        )

    def _reject_missing_end(
        self,
        keyword: TokenType,
        opener: int | None,
        closer: int,
        written: TokenType | None = None,
    ) -> None:
        """The ``end`` or ``}`` at token ``closer`` lines up with a block around
        the innermost one, and not with the innermost: that one has no ``end``.

        ``written`` is the block keyword after ``end``, if there is one.
        """
        inner = opener if opener is not None else self._open_declaration(keyword)
        if inner is None and written is None:
            return
        if inner is not None and self._lines_up(closer, inner):
            return
        if not any(
            (written is None or self.tokens[index].type is written)
            and self._lines_up(closer, index)
            for index in self._enclosing_blocks(keyword, inner)
        ):
            return
        word = token_type_to_str(keyword).strip("'")
        where = "" if inner is None else f" on line {self.tokens[inner].location.line}"
        location = self.tokens[closer].location
        text = str(self.tokens[closer].value)
        if written is not None:
            text += " " + token_type_to_str(written).strip("'")
        raise ParseError(
            f"The '{word}'{where} has no 'end {word}': write it before this '{text}'",
            location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            () if inner is None else self._insert_end_fix(word, inner, closer),
        )

    def _insert_end_fix(self, word: str, opener: int, closer: int) -> tuple[Fix, ...]:
        """Add ``end <word>`` on a line of its own above the token ``closer``.

        None when a line between them is not indented under the block: whether
        it belongs to the block is then the author's to say.
        """
        end = self.tokens[closer].location
        start = self._line_start(opener).location
        begins_line = self._line_start(closer) is self.tokens[closer]
        if self._source_lines is None or not begins_line:
            return ()
        indent = self._source_lines[start.line - 1][: start.column - 1]
        if indent.strip():
            return ()
        for index in range(opener + 1, closer):
            token = self.tokens[index]
            if (
                token.location.line > self.tokens[index - 1].location.line
                and token.location.column <= start.column
                and token.type not in (TokenType.ELSE, TokenType.BAR)
            ):
                return ()
        above = SourceLocation(end.line, 1, end.filename)
        return (insert_fix(f"Add 'end {word}'", [(above, f"{indent}end {word}\n")]),)

    def _enclosing_blocks(self, keyword: TokenType, inner: int | None) -> list[int]:
        """The blocks open around the innermost one, ``inner``."""
        if keyword is TokenType.TRAIT:
            return []  # Nothing encloses it; its methods' `func` opens no block.
        blocks: list[int | None] = [
            *self._open_blocks,
            *map(self._open_declaration, _DECLARATION_KEYWORDS),
        ]
        return [index for index in blocks if index is not None and index != inner]

    def _open_declaration(self, keyword: TokenType) -> int | None:
        """The index of the last ``keyword`` token, unless an ``end`` closed it.

        For the blocks that hold no other of their kind (``func``, ``impl``).
        """
        if keyword not in _DECLARATION_KEYWORDS:
            return None
        if self._declarations is None:
            # Read once: a scan back from every missing `end` is quadratic.
            self._declarations = {kind: [] for kind in _DECLARATION_KEYWORDS}
            for index, token in enumerate(self.tokens):
                if token.type in self._declarations:
                    self._declarations[token.type].append(index)
        written = self._declarations[keyword]
        before = bisect_left(written, self.pos)
        if before == 0:
            return None
        last = written[before - 1]
        closes = last > 0 and self.tokens[last - 1].type is TokenType.END
        return None if closes else last

    def _line_start(self, index: int) -> Token:
        """The first token on the line of the token at ``index``."""
        line = self.tokens[index].location.line
        while index > 0 and self.tokens[index - 1].location.line == line:
            index -= 1
        return self.tokens[index]

    def _lines_up(self, closer: int, opener: int) -> bool:
        """Whether the layout pairs the two: the same indentation, or the same
        line for an ``end`` that does not start its line."""
        end = self.tokens[closer]
        if self._line_start(closer) is not end:
            return end.location.line == self.tokens[opener].location.line
        return end.location.column == self._line_start(opener).location.column

    def _reject_let_mut(self, let_token: Token) -> None:
        """`let mut x = ...` is Rust; Geno declares a mutable binding with `var`."""
        current = self._current()
        if not (
            current.type is TokenType.IDENTIFIER
            and current.value == "mut"
            and self._peek(1).type is TokenType.IDENTIFIER
        ):
            return
        start, mut = let_token.location, current.location
        raise ParseError(
            "Geno has no 'let mut'; declare a mutable variable with 'var'",
            start,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (
                Fix(
                    "Use 'var'",
                    (
                        TextEdit(
                            start.line, start.column, mut.line, mut.column + 3, "var"
                        ),
                    ),
                ),
            ),
        )

    def _contract_clause_source(self, keyword: Token) -> str | None:
        """The quoted text of the clause whose keyword is *keyword*.

        Called right after the condition is parsed, so the current token is
        the first one after it. ``None`` when the source text is unknown.
        """
        lines = self._source_lines
        if lines is None:
            return None
        start = keyword.location
        end = self._token_start(self._current())
        start_line, start_column = start.line, start.column + len(str(keyword.value))
        if not 0 < start_line <= end.line <= len(lines):
            return None
        if start_line == end.line:
            raw = lines[start_line - 1][start_column - 1 : end.column - 1]
        else:
            raw = "\n".join(
                [
                    lines[start_line - 1][start_column - 1 :],
                    *lines[start_line : end.line - 1],
                    lines[end.line - 1][: end.column - 1],
                ]
            )
        return contract_clause_text(raw)

    def _source_between(self, start: SourceLocation, end: SourceLocation) -> str | None:
        """The source text from ``start`` up to ``end``, when it is known."""
        lines = self._source_lines
        if lines is None or not (0 < start.line <= end.line <= len(lines)):
            return None
        if start.line == end.line:
            text: str = lines[start.line - 1]
            return text[start.column - 1 : end.column - 1]
        return "\n".join(
            [lines[start.line - 1][start.column - 1 :]]
            + lines[start.line : end.line - 1]
            + [lines[end.line - 1][: end.column - 1]]
        )

    @staticmethod
    def _token_start(token: Token) -> SourceLocation:
        """Where a token's text starts: an f-string is located at its quote."""
        location = token.location
        if token.type is not TokenType.FSTRING:
            return location
        return SourceLocation(location.line, location.column - 1, location.filename)

    @staticmethod
    def _token_end(token: Token) -> SourceLocation:
        """Where a name's or a one-character token's text ends."""
        location = token.location
        width = (
            len(token.value)
            if token.type in (TokenType.IDENTIFIER, TokenType.TYPE_IDENTIFIER)
            else 1
        )
        return SourceLocation(location.line, location.column + width, location.filename)

    def _parse_braced_fields(
        self, *, shorthand: bool = False
    ) -> tuple[list[tuple[str, str | None]], str | None, Token]:
        """Read ``name: value, ...}`` written in another language's braces.

        Returns each field's name and value source text (``None`` when the
        source is unknown), the source of a ``..base`` entry (Rust) when
        ``shorthand`` allows one along with a bare ``name``, and the ``}``.
        """
        fields: list[tuple[str, str | None]] = []
        base: str | None = None
        while not self._check(TokenType.RBRACE, TokenType.EOF):
            if (
                shorthand
                and self._check(TokenType.DOT)
                and self._peek(1).type is TokenType.DOT
            ):
                self._advance()
                self._advance()
                base_start = self._token_start(self._current())
                self._parse_expression()
                base = self._source_between(base_start, self._current().location)
            else:
                name = self._expect(TokenType.IDENTIFIER, "Expected a field name")
                if shorthand and self._check(
                    TokenType.COMMA, TokenType.SEMICOLON, TokenType.RBRACE
                ):
                    fields.append((name.value, name.value))
                else:
                    if not self._match(TokenType.ASSIGN):
                        self._expect(TokenType.COLON)
                    value_start = self._token_start(self._current())
                    self._parse_expression()
                    fields.append(
                        (
                            name.value,
                            self._source_between(value_start, self._current().location),
                        )
                    )
            if not self._match(TokenType.COMMA, TokenType.SEMICOLON):
                break
        close = self._expect(TokenType.RBRACE)
        return fields, base, close

    def _contains_comment(self, start: SourceLocation, end: SourceLocation) -> bool:
        """Whether a comment is written between ``start`` and ``end``; true
        when the source is unknown, so a fix never deletes one unseen."""
        text = self._source_between(start, end)
        if text is None:
            return True
        index = 0
        while index < len(text):
            if text[index] == '"':
                index = string_literal_end(text, index)
                continue
            if text.startswith(("//", "/*"), index):
                return True
            index += 1
        return False

    def _rewrite_fix(
        self, title: str, start: SourceLocation, close: Token, text: str | None
    ) -> tuple[Fix, ...]:
        """A fix replacing ``start`` through the ``}`` token ``close`` with
        ``text``; none when the text is unknown, or when the span holds a
        comment, which the rewrite would delete or leave open."""
        end = close.location
        after_close = SourceLocation(end.line, end.column + 1, end.filename)
        if text is None or self._contains_comment(start, after_close):
            return ()
        return (
            Fix(
                title,
                (TextEdit(start.line, start.column, end.line, end.column + 1, text),),
            ),
        )

    @staticmethod
    def _field_list(fields: list[tuple[str, str | None]]) -> str | None:
        """``name: value, ...`` for fields whose values' source is known."""
        if any(value is None for _name, value in fields):
            return None
        return ", ".join(f"{name}: {(value or '').strip()}" for name, value in fields)

    def _next_arm(self, arms: Sequence[MatchArm]) -> NextArm | None:
        """Where a match that ends at the current token takes another arm."""
        end = self._current().location
        lines = self._source_lines
        if lines is None or not 0 < end.line <= len(lines):
            return None
        if lines[end.line - 1][: end.column - 1].strip():
            return NextArm(end, "| ", " ")
        indent = lines[end.line - 1][: end.column - 1]
        for arm in arms:
            line = lines[arm.location.line - 1]
            if line.lstrip().startswith("|"):
                indent = line[: line.index("|")]
                break
        start = SourceLocation(end.line, 1, end.filename)
        return NextArm(start, f"{indent}| ", "\n")

    def _token_source_end(self, token: Token) -> SourceLocation | None:
        """Where ``token``'s text ends in the source, when it is known."""
        lines = self._source_lines
        start = token.location
        if lines is None or not 0 < start.line <= len(lines):
            return None
        if token.type in (TokenType.STRING, TokenType.FSTRING):
            # The value has its escapes decoded: read the literal again.
            try:
                return self._literal_end(token, lines[start.line - 1])
            except LexerError:  # It goes on below this line.
                return self._literal_end(token, "\n".join(lines[start.line - 1 :]))
        if token.type in (TokenType.INTEGER, TokenType.FLOAT):
            number = _NUMBER_RE.match(lines[start.line - 1], start.column - 1)
            if number is None:
                return None
            width = number.end() - number.start()
        else:
            width = len(str(token.value))
        return SourceLocation(start.line, start.column + width, start.filename)

    @staticmethod
    def _literal_end(token: Token, text: str) -> SourceLocation:
        """Where the string literal ``token`` ends; ``text`` starts at its line."""
        start = token.location
        lexer = Lexer(text, start.filename)
        lexer.pos = start.column - 1
        lexer.line, lexer.column = start.line, start.column
        if token.type is TokenType.STRING:
            lexer._read_string()
        else:
            lexer._read_fstring()
        return lexer._current_location()

    def _line_reaches(
        self,
        offset: int,
        targets: Collection[TokenType],
        *,
        wraps: bool = False,
        limit: int = _LINE_SEARCH_LIMIT,
    ) -> Token | None:
        """The first of ``targets`` on this line from ``offset`` on, outside
        brackets and before anything that starts or ends a statement.

        With ``wraps``, a target that starts a following line counts too. The
        search ends after ``limit`` tokens: each statement of a block written
        on one line may ask.
        """
        line = self._current().location.line
        depth = 0
        for _searched in range(limit):
            token = self._peek(offset)
            if depth == 0 and token.type in targets:
                if wraps or token.location.line == line:
                    return token
            if (
                token.location.line != line
                or token.type is TokenType.EOF
                or (depth == 0 and token.type in _STATEMENT_TOKENS)
            ):
                return None
            if token.type in (TokenType.LPAREN, TokenType.LBRACKET, TokenType.LBRACE):
                depth += 1
            elif token.type in (
                TokenType.RPAREN,
                TokenType.RBRACKET,
                TokenType.RBRACE,
            ):
                depth -= 1
                if depth < 0:
                    return None
            offset += 1
        return None

    def _is_expression(self, start: int, stop: int) -> bool:
        """Whether the tokens from ``start`` up to ``stop`` are one expression."""
        parser = type(self)([*self.tokens[start:stop], self._eof_token])
        try:
            parser._parse_expression()
        except ParseError:
            return False
        return parser._check(TokenType.EOF)

    # ------------------------------------------------------------------
    # Other languages' spellings, each rejected with a message that names
    # Geno's form and, where the rewrite is certain, a fix.
    # ------------------------------------------------------------------

    def _reject_semicolon(self, *, own_line: bool = False) -> None:
        """``return x;`` (C, JavaScript, Rust): a Geno statement ends with its line.

        With ``own_line``, a statement after the ``;`` needs a line of its own.
        """
        current = self._current()
        if current.type is not TokenType.SEMICOLON:
            return
        location = current.location
        following = self._peek(1)
        message = "Geno ends a statement at the end of its line; remove the ';'"
        fixes: tuple[Fix, ...] = (replace_fix(location, ";", "", "Remove ';'"),)
        if following.type in (TokenType.LPAREN, TokenType.LBRACKET, TokenType.MINUS):
            # `x; (1, 2)` would become a call and `x; -1` a subtraction, on one
            # line or two.
            message = (
                "Geno has no ';', and without it "
                f"'{following.value}' continues the statement before it: "
                "start the next statement with 'let'"
            )
            fixes = ()
        elif (
            own_line
            and following.location.line == location.line
            and following.type not in _STATEMENT_ENDS
        ):
            message = (
                "Geno ends a statement at the end of its line: start the next "
                "statement on a new line instead of after ';'"
            )
            fixes = self._split_line_fix(location)
        raise ParseError(message, location, ErrorCode.PARSE_INVALID_SYNTAX, fixes)

    def _split_line_fix(self, semicolon: SourceLocation) -> tuple[Fix, ...]:
        """Replace a ``;`` with a line break and the line's indentation."""
        if self._source_lines is None:
            return ()
        text = self._source_lines[semicolon.line - 1]
        indent = text[: len(text) - len(text.lstrip())]
        rest = text[semicolon.column :]
        end = semicolon.column + 1 + len(rest) - len(rest.lstrip())
        return (
            Fix(
                "Start a new line",
                (
                    TextEdit(
                        semicolon.line,
                        semicolon.column,
                        semicolon.line,
                        end,
                        "\n" + indent,
                    ),
                ),
            ),
        )

    def _reject_case_arm(self) -> None:
        """``case 1 -> ...`` (Scala, Swift) or ``case 1:`` (Python, C).

        A Geno arm starts with ``|``. A variable or function may be named
        ``case``, so only a ``->`` or ``:`` later on the line, which no
        statement that starts with a name has, makes it an arm.
        """
        current = self._current()
        if current.type is not TokenType.IDENTIFIER or current.value != "case":
            return
        following = self._peek(1)
        targets = {TokenType.ARROW, TokenType.COLON}
        if following.type not in _VALUE_STARTS:
            targets.add(TokenType.BAR)  # `| 1 -> case(1) | 2 -> ...` on one line
        marker = self._line_reaches(1, targets)
        if marker is None or marker is following or marker.type is TokenType.BAR:
            return
        start = current.location
        fix = replace_fix(start, "case", "|")
        if marker.type is TokenType.COLON and not self._line_reaches(
            1, {TokenType.ARROW}
        ):
            after = marker.location
            arrow = TextEdit(
                after.line, after.column, after.line, after.column + 1, " ->"
            )
            fix = Fix("Write '| ... ->'", (*fix.edits, arrow))
        raise ParseError(
            "Geno starts each match arm with '|', not 'case'",
            start,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (fix,),
        )

    def _reject_foreign_statement_keyword(self) -> None:
        """``const x = 1``, ``raise E``, ``assert c`` outside a test block."""
        self._reject_case_arm()
        current = self._current()
        following = self._peek(1)
        same_line = following.location.line == current.location.line
        if (
            current.type is TokenType.IDENTIFIER
            and current.value == "const"
            and following.type is TokenType.IDENTIFIER
            and same_line
        ):
            raise ParseError(
                "Geno has no 'const'; declare an immutable binding with 'let'",
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(current.location, "const", "let"),),
            )
        if (
            current.type is TokenType.IDENTIFIER
            and current.value == "raise"
            and same_line
            and following.type
            in (
                TokenType.STRING,
                TokenType.FSTRING,
                TokenType.TYPE_IDENTIFIER,
                TokenType.IDENTIFIER,
            )
        ):
            raise ParseError(
                "Geno has no 'raise'. Return Err(...) from a function that "
                'returns Result, or call panic("...") for a bug',
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                self._raise_fix(),
            )
        if (
            current.type is TokenType.IDENTIFIER
            and current.value == "switch"
            and same_line
            and (
                following.type in (TokenType.IDENTIFIER, TokenType.TYPE_IDENTIFIER)
                or (following.type is TokenType.LPAREN and self._switch_block_follows())
            )
        ):
            raise ParseError(
                "Geno has no 'switch': write 'match value', an arm per case as "
                "'| pattern -> ...', and 'end match'",
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(current.location, "switch", "match"),),
            )
        if current.type is TokenType.ASSERT and not self._in_test_block:
            raise ParseError(
                "'assert' is only allowed in a test block. In a function, state "
                "the condition as 'requires', or write "
                "'if not (condition) then panic(\"...\") end if'",
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )

    def _raise_fix(self) -> tuple[Fix, ...]:
        """``raise "message"`` is a bug report: ``panic("message")``.

        Only for a message that is text, a string or strings joined with ``+``,
        and that ends the statement.
        """
        start = self.pos
        word = self._advance().location
        first = self._current().location
        try:
            message = self._parse_expression()
            last = self.tokens[self.pos - 1]
            following = self._current()
        except ParseError:
            return ()
        finally:
            self._restore_postfix_position(start)
        while isinstance(message, BinaryOp) and message.operator == "+":
            message = message.left
        end = self._token_source_end(last)
        if (
            not isinstance(message, StringLiteral)
            or end is None
            or (
                following.location.line == end.line
                and following.type not in _STATEMENT_ENDS
            )
        ):
            return ()
        opening = TextEdit(word.line, word.column, first.line, first.column, "panic(")
        closing = TextEdit(end.line, end.column, end.line, end.column, ")")
        return (Fix("Call panic(...)", (opening, closing)),)

    def _switch_block_follows(self) -> bool:
        """``switch (x) {`` or ``switch (x):``, not a call ``switch(x)``.

        At ``switch`` with ``(`` next: the token after the matching ``)``, on
        the same line, opens a block. A function may be named ``switch``.
        """
        line = self._current().location.line
        depth = 0
        offset = 1
        while True:
            token = self._peek(offset)
            if token.type is TokenType.EOF or token.location.line != line:
                return False
            if token.type is TokenType.LPAREN:
                depth += 1
            elif token.type is TokenType.RPAREN:
                depth -= 1
                if depth == 0:
                    after = self._peek(offset + 1)
                    return after.location.line == line and after.type in (
                        TokenType.LBRACE,
                        TokenType.COLON,
                    )
            offset += 1

    def _at_double(self, sign: TokenType, offset: int) -> bool:
        """``++`` or ``--``, two tokens in Geno, starts ``offset`` tokens ahead."""
        first, second = self._peek(offset), self._peek(offset + 1)
        return (
            first.type is sign
            and second.type is sign
            and first.location.line == second.location.line
            and first.location.column + 1 == second.location.column
        )

    def _step_fix(self, first: Token, last: Token, text: str) -> tuple[Fix, ...]:
        """Write ``i += 1`` or ``i -= 1`` for the tokens of an ``i++`` or ``i--``."""
        start, end = first.location, self._token_end(last)
        edit = TextEdit(start.line, start.column, end.line, end.column, text)
        return (Fix(f"Write '{text}'", (edit,)),)

    def _reject_diamond_operator(self, less: Token) -> None:
        """``a <> b`` (SQL, Pascal, BASIC): Geno writes ``a != b``."""
        greater = self._current()
        if not (
            greater.type is TokenType.GT
            and greater.location.line == less.location.line
            and greater.location.column == less.location.column + 1
        ):
            return
        raise ParseError(
            "Geno writes '!=' for 'not equal', not '<>'",
            less.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (replace_fix(less.location, "<>", "!="),),
        )

    def _reject_new_keyword(self, new: Token) -> None:
        """``new Point(1, 2)`` (Java, JavaScript, C#): call the constructor."""
        name = self._peek(1)
        if not (
            name.type is TokenType.TYPE_IDENTIFIER
            and name.location.line == new.location.line
        ):
            return
        raise ParseError(
            f"Geno has no 'new': call the constructor, as in {name.value}(...)",
            new.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (
                Fix(
                    "Remove 'new'",
                    (
                        TextEdit(
                            new.location.line,
                            new.location.column,
                            name.location.line,
                            name.location.column,
                            "",
                        ),
                    ),
                ),
            ),
        )

    def _reject_c_style_for(self) -> None:
        """``for (i = 0; i < n; i++)`` / ``for (int i = 0; ...)``."""
        if self._current_type is not TokenType.LPAREN:
            return
        first, second = self._peek(1), self._peek(2)
        declares = first.type in (TokenType.LET, TokenType.VAR) or (
            first.type is TokenType.IDENTIFIER
            and first.value in ("int", "let", "var", "auto", "size_t")
            and second.type is TokenType.IDENTIFIER
        )
        if not (declares or second.type is TokenType.ASSIGN):
            return
        raise ParseError(
            "Geno has no C-style for loop: count with a range, as in "
            "'for i in range(0, n) do' (range stops before n)",
            self._current().location,
            ErrorCode.PARSE_INVALID_SYNTAX,
        )

    def _reject_lambda_result_type(self) -> None:
        """``fn(x: Int): Int -> x + 1``: a lambda's result type is inferred."""
        colon = self._advance()
        self._parse_type()
        following = self._current()
        fixes: tuple[Fix, ...] = ()
        if following.type in (TokenType.ARROW, TokenType.DO) and (
            following.location.line == colon.location.line
        ):
            fixes = (
                Fix(
                    "Remove the result type",
                    (
                        TextEdit(
                            colon.location.line,
                            colon.location.column,
                            following.location.line,
                            following.location.column,
                            " ",
                        ),
                    ),
                ),
            )
        raise ParseError(
            "A lambda's result type is inferred from its body: write "
            "fn(x: Int) -> x + 1, without ': Type'",
            colon.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _reject_from_import(self, from_token: Token, module_token: Token) -> None:
        """``from Math import sqrt, abs`` (Python): ``import Math (sqrt, abs)``."""
        module = module_token.value[:1].upper() + module_token.value[1:]
        line = from_token.location.line
        words: list[Token] = []
        self._advance()  # `from`
        self._advance()  # the module
        # The whole line is this import: parsing resumes after it.
        while self._current().location.line == line and not self._check(TokenType.EOF):
            words.append(self._advance())
        items = _python_import_items(words[1:])
        text = f"import {module}"
        if items:
            text += f" ({', '.join(items)})"
        fixes: tuple[Fix, ...] = ()
        if items is not None and words[0].type is TokenType.IMPORT:
            end = self._token_end(words[-1])
            fixes = (
                Fix(
                    f"Write '{text}'",
                    (
                        TextEdit(
                            line, from_token.location.column, end.line, end.column, text
                        ),
                    ),
                ),
            )
        raise ParseError(
            f"Geno writes 'import Module' or 'import Module (name, ...)': {text}",
            from_token.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _reject_foreign_declaration(self) -> None:
        """A top-level declaration in another language's words.

        ``def``/``function``/``fun``/``fn`` name a function, ``struct``,
        ``class``, ``enum``, ``interface`` and ``const`` name the forms Geno
        writes with ``type``, ``trait`` and ``let``.
        """
        current = self._current()
        following = self._peek(1)
        if following.location.line != current.location.line:
            return
        word = current.value if current.type is TokenType.IDENTIFIER else None
        if current.type is TokenType.FN:
            word = "fn"
        if word is None:
            return
        location = current.location
        if word in ("pub", "public") and following.type in (
            TokenType.FUNC,
            TokenType.TYPE,
            TokenType.LET,
        ):
            raise ParseError(
                f"Geno marks a public definition with 'export', not '{word}'",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(location, word, "export"),),
            )
        if word in ("use", "using", "include") and following.type in (
            TokenType.TYPE_IDENTIFIER,
            TokenType.IDENTIFIER,
        ):
            module = following.value[:1].upper() + following.value[1:]
            end = self._token_end(following)
            is_path = self._peek(2).type is TokenType.COLON  # `use math::sqrt`
            raise ParseError(
                f"Geno imports a module with 'import', as in import {module}",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                ()
                if is_path
                else (
                    Fix(
                        f"Write 'import {module}'",
                        (
                            TextEdit(
                                location.line,
                                location.column,
                                end.line,
                                end.column,
                                f"import {module}",
                            ),
                        ),
                    ),
                ),
            )
        if word == "from" and following.type in (
            TokenType.TYPE_IDENTIFIER,
            TokenType.IDENTIFIER,
        ):
            self._reject_from_import(current, following)
        if word in _FOREIGN_FUNCTION_WORDS and following.type is TokenType.IDENTIFIER:
            raise ParseError(
                f"Geno declares a function with 'func', not '{word}'",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(location, word, "func"),),
            )
        if word == "const" and following.type in (
            TokenType.IDENTIFIER,
            TokenType.TYPE_IDENTIFIER,
        ):
            raise ParseError(
                "Geno has no 'const'; declare a module constant with 'let'",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(location, "const", "let"),),
            )
        if following.type is not TokenType.TYPE_IDENTIFIER:
            return
        name = following.value
        if word in ("struct", "record", "data"):
            fixes: tuple[Fix, ...] = ()
            brace = self._peek(2)
            if brace.type is TokenType.LBRACE and brace.location.line == location.line:
                # `struct P { x: Int }` becomes `type P = { x: Int }`, whose own
                # fix then writes the constructor.
                fixes = (
                    Fix(
                        f"Write 'type {name} ='",
                        (
                            TextEdit(
                                location.line,
                                location.column,
                                location.line,
                                location.column + len(word),
                                "type",
                            ),
                            TextEdit(
                                brace.location.line,
                                brace.location.column,
                                brace.location.line,
                                brace.location.column,
                                "= ",
                            ),
                        ),
                    ),
                )
            raise ParseError(
                "Geno declares a record as a type with one constructor: "
                f"type {name} = {name}(field: Type, ...)",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                fixes,
            )
        if word == "class":
            raise ParseError(
                "Geno has no classes. Declare the data as a type with one "
                f"constructor, type {name} = {name}(field: Type, ...), and its "
                "operations as functions that take it",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        if word == "enum":
            raise ParseError(
                "Geno declares an enumeration as a type with variants: "
                f"type {name} = First | Second",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                self._enum_fix(name),
            )
        if word in ("interface", "protocol"):
            raise ParseError(
                f"Geno declares an interface as a trait: trait {name} ... end trait",
                location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )

    def _enum_fix(self, name: str) -> tuple[Fix, ...]:
        """Rewrite ``enum Name { A, B }`` as ``type Name = A | B``.

        Only for variants that are bare names: a variant with a payload, or a
        comment in the braces, gets no fix.
        """
        brace = self._peek(2)
        if brace.type is not TokenType.LBRACE:
            return ()
        variants: list[str] = []
        offset = 3
        while True:
            token = self._peek(offset)
            if token.type is TokenType.RBRACE:
                break
            if token.type is not TokenType.TYPE_IDENTIFIER:
                return ()
            variants.append(token.value)
            offset += 1
            separator = self._peek(offset)
            if separator.type is TokenType.COMMA:
                offset += 1
            elif separator.type is not TokenType.RBRACE:
                return ()
        if not variants:
            return ()
        return self._rewrite_fix(
            f"Write 'type {name} = {' | '.join(variants)}'",
            self._current().location,
            self._peek(offset),
            f"type {name} = {' | '.join(variants)}",
        )

    def _reject_range_operator(self) -> None:
        """``for i in 0..n do`` (Rust, Swift, Kotlin): Geno writes ``range(0, n)``.

        Called at the start of a ``for`` loop's iterable. ``a..b`` and Swift's
        ``a..<b`` exclude ``b`` and ``a..=b`` includes it, so each has a fix;
        ``a...b`` means different things in different languages and has none.
        """
        start = self._current()
        offset = 0
        depth = 0
        dots = -1
        while True:
            token = self._peek(offset)
            if token.type is TokenType.EOF or (
                token.type is TokenType.DO and depth == 0
            ):
                break
            if token.location.line != start.location.line:
                return
            if token.type in (TokenType.LPAREN, TokenType.LBRACKET):
                depth += 1
            elif token.type in (TokenType.RPAREN, TokenType.RBRACKET):
                depth -= 1
            elif (
                depth == 0
                and token.type is TokenType.DOT
                and self._peek(offset + 1).type is TokenType.DOT
            ):
                dots = offset
                break
            offset += 1
        if dots < 0:
            return
        first_dot = self._peek(dots)
        marker = self._peek(dots + 2)
        inclusive = marker.type is TokenType.ASSIGN
        exclusive_swift = marker.type is TokenType.LT
        ambiguous = marker.type is TokenType.DOT
        upper_offset = dots + (3 if inclusive or exclusive_swift or ambiguous else 2)
        end_offset = upper_offset
        while self._peek(end_offset).type not in (TokenType.DO, TokenType.EOF):
            end_offset += 1
        do_token = self._peek(end_offset)
        fixes: tuple[Fix, ...] = ()
        lower = self._source_between(start.location, first_dot.location)
        upper = self._source_between(
            self._peek(upper_offset).location, do_token.location
        )
        if (
            not ambiguous
            and do_token.type is TokenType.DO
            and do_token.location.line == start.location.line
            and lower is not None
            and upper is not None
            and self._is_expression(self.pos, self.pos + dots)
            and self._is_expression(self.pos + upper_offset, self.pos + end_offset)
        ):
            stop = upper.strip()
            if inclusive:
                looser = self._line_reaches(
                    upper_offset, _LOOSER_THAN_PLUS, limit=self._tokens_len
                )
                if looser is not None:
                    stop = f"({stop})"
                stop += " + 1"
            text = f"range({lower.strip()}, {stop}) "
            fixes = (
                Fix(
                    f"Write '{text.strip()}'",
                    (
                        TextEdit(
                            start.location.line,
                            start.location.column,
                            do_token.location.line,
                            do_token.location.column,
                            text,
                        ),
                    ),
                ),
            )
        raise ParseError(
            "Geno has no range operator: write range(start, stop), which counts "
            "from start up to stop - 1",
            first_dot.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _reject_missing_initializer(
        self, keyword: str, name: str, location: SourceLocation
    ) -> None:
        """``let x: Int`` with no value: Geno has no uninitialized bindings.

        Reported at the binding rather than at the next line's first token.
        """
        current = self._current()
        if current.type is TokenType.ASSIGN or (
            current.location.line == location.line and current.type is not TokenType.EOF
        ):
            return
        raise ParseError(
            f"'{keyword} {name}' needs a value: write '{keyword} {name} = ...'. "
            "Geno has no uninitialized variables; start a 'var' at a value "
            'such as 0, "" or [] and assign it later',
            location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
        )

    def _reject_ternary(self, question: Token) -> None:
        """``c ? a : b`` (C, JavaScript): Geno writes ``if c then a else b end if``.

        Called after a ``?`` postfix. A value and then a ``:`` can only be a
        ternary; a value alone may be the next statement of a one-line block.
        """
        current = self._current()
        if (
            current.location.line != question.location.line
            or current.type not in _VALUE_STARTS
            or self._line_reaches(1, (TokenType.COLON,), wraps=True) is None
        ):
            return
        raise ParseError(
            "Geno has no '? :' operator: write 'if condition then a else b end if'",
            question.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
        )

    def _reject_lowercase_type(self) -> None:
        """``x: int`` or ``-> str``: Geno's type names are capitalized."""
        current = self._current()
        if current.type is not TokenType.IDENTIFIER:
            return
        if current.value == "number":
            raise ParseError(
                "Geno has no 'number' type: write Int for whole numbers or Float "
                "for decimals",
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        geno_name = _FOREIGN_TYPE_NAMES.get(current.value)
        if geno_name is None:
            return
        raise ParseError(
            f"Geno type names are capitalized: write '{geno_name}', not "
            f"'{current.value}'",
            current.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (replace_fix(current.location, current.value, geno_name),),
        )

    def _reject_angle_type_arguments(self, name: Token) -> None:
        """``List<Int>`` (Java, TypeScript, Rust): Geno writes ``List[Int]``.

        Called with the type's name token when ``<`` follows it. The fix
        rewrites every ``<`` and ``>`` of the type, nested ones included,
        when the closing ``>`` is found on the same line.
        """
        opening = self._current()
        edits: list[TextEdit] = []
        depth = 0
        offset = 0
        while True:
            token = self._peek(offset)
            if token.location.line != opening.location.line or token.type is (
                TokenType.EOF
            ):
                edits = []
                break
            loc = token.location
            if token.type is TokenType.LT:
                depth += 1
                edits.append(
                    TextEdit(loc.line, loc.column, loc.line, loc.column + 1, "[")
                )
            elif token.type is TokenType.GT:
                depth -= 1
                edits.append(
                    TextEdit(loc.line, loc.column, loc.line, loc.column + 1, "]")
                )
            elif token.type is TokenType.RSHIFT:
                depth -= 2
                edits.append(
                    TextEdit(loc.line, loc.column, loc.line, loc.column + 2, "]]")
                )
            elif token.type not in (
                TokenType.TYPE_IDENTIFIER,
                TokenType.IDENTIFIER,
                TokenType.COMMA,
                TokenType.LPAREN,
                TokenType.RPAREN,
                TokenType.ARROW,
            ):
                edits = []
                break
            if depth <= 0:
                if depth < 0:
                    edits = []
                break
            offset += 1
        fixes = (
            (Fix("Write type arguments in brackets", tuple(edits)),) if edits else ()
        )
        shown, written = f"{name.value}[Int]", f"{name.value}<...>"
        if edits:
            last = edits[-1]
            text = self._source_between(
                name.location,
                SourceLocation(last.end_line, last.end_column, name.location.filename),
            )
            if text is not None:
                written = text
                shown = text.replace("<", "[").replace(">", "]")
        raise ParseError(
            f"Geno writes type arguments in brackets, as in {shown}, not {written}",
            opening.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _error(
        self,
        message: str,
        error_code: ErrorCode = ErrorCode.PARSE_INVALID_SYNTAX,
    ) -> ParseError:
        """Create a categorized parse error at the current location."""
        return ParseError(message, self._current().location, error_code)

    def _record_error(self, error: ParseError) -> None:
        """Record an error for later reporting."""
        # Avoid duplicate errors at the same location
        if not self.errors or self.errors[-1].location != error.location:
            self.errors.append(error)
        self._panic_mode = True

    def _synchronize_to_definition(self) -> None:
        """Synchronize to the start of the next top-level definition."""
        self._panic_mode = False
        start = self.pos

        while not self._check(TokenType.EOF):
            if self.pos > start and self._at_extern_keyword():
                return  # A later `extern func` starts a definition.
            # `end func` closes the definition that failed; stopping at its
            # `func` would report "Expected function name" as a second error,
            # as would stopping at a reserved word used as a name (`p.type`).
            if (
                self._current().type
                in {
                    TokenType.FUNC,
                    TokenType.TYPE,
                    TokenType.IMPORT,
                    TokenType.TRAIT,
                    TokenType.IMPL,
                    TokenType.TEST,
                }
                and not self._starts_no_definition()
            ):
                if not self._func_of_failed_extern():
                    return
            self._advance()

    def _starts_no_definition(self) -> bool:
        """Whether the definition keyword at the current token starts nothing."""
        if self.pos == 0:
            return False
        previous = self.tokens[self.pos - 1]
        return previous.type is TokenType.END or (
            previous.type in _BEFORE_NO_DEFINITION
            and previous.location.line == self._current().location.line
        )

    def _at_extern_keyword(self) -> bool:
        """At the contextual ``extern`` of ``extern func`` or ``extern async func``."""
        current = self._current()
        if current.type is not TokenType.IDENTIFIER or current.value != "extern":
            return False
        following = self._peek(1).type
        return following is TokenType.FUNC or (
            following is TokenType.ASYNC and self._peek(2).type is TokenType.FUNC
        )

    def _func_of_failed_extern(self) -> bool:
        """``func`` of the ``extern func`` (or ``extern async func``) that failed.

        Restarting there would read the extern's ``python "m:f"`` bindings as a
        function body and report them as a second error. (A later extern is
        restarted at its ``extern``, before this is reached.)
        """
        if not self._check(TokenType.FUNC):
            return False
        index = self.pos - 1
        if index >= 0 and self.tokens[index].type is TokenType.ASYNC:
            index -= 1
        return (
            index >= 0
            and self.tokens[index].type is TokenType.IDENTIFIER
            and self.tokens[index].value == "extern"
        )

    # Cross-mixin parse hooks. Concrete implementations live in the parser
    # mixins / Parser class, but declaring them here keeps mypy aware that
    # every parser instance exposes the full parsing surface.

    def _parse_expression(self) -> Expression:
        raise NotImplementedError

    def _parse_statement_list(self) -> list[Statement]:
        raise NotImplementedError

    def _restore_postfix_position(self, pos: int) -> None:
        raise NotImplementedError

    def _parse_type(self) -> TypeAnnotation:
        raise NotImplementedError

    def _parse_pattern(self) -> Pattern:
        raise NotImplementedError

    def _parse_arm_patterns(self) -> list[Pattern]:
        raise NotImplementedError

    @staticmethod
    def _or_pattern_arms(
        patterns: list[Pattern],
        guard: Expression | None,
        body: list[Statement],
        location: SourceLocation,
    ) -> list[MatchArm]:
        raise NotImplementedError

    def _parse_parameter_list(
        self, *, allow_inferred_types: bool = False
    ) -> list[Parameter]:
        raise NotImplementedError

    def _parse_loop_binding(
        self,
    ) -> tuple[str, TypeAnnotation, TuplePattern | None]:
        raise NotImplementedError

    @staticmethod
    def _unpack_loop_body(
        name: str, pattern: TuplePattern, body: list[Statement]
    ) -> list[Statement]:
        raise NotImplementedError

    @staticmethod
    def _unpack_loop_value(
        name: str, pattern: TuplePattern, value: Expression
    ) -> MatchExpr:
        raise NotImplementedError

    def _reject_arrow_lambda(self, argument_start: int) -> None:
        raise NotImplementedError

    def _parse_effect_list(self, *, in_type: bool = False) -> list[str]:
        """Parse a comma-separated list of effect names.

        The effects of a function type (*in_type*) may stand before another
        parameter, field, tuple element or type argument, so there the list
        ends at a comma that no effect name follows.
        """
        effects: list[str] = []
        while True:
            tok = self._current()
            if tok.type is TokenType.THROW:
                raise self._error(REMOVED_THROW_EFFECT, ErrorCode.PARSE_REMOVED_SYNTAX)
            if tok.type is not TokenType.IDENTIFIER:
                after = "','" if effects else "'with'"
                raise self._error(f"Expected effect name after {after}")
            self._advance()
            effects.append(tok.value)
            if in_type and not self._comma_continues_effects():
                return effects
            if not self._match(TokenType.COMMA):
                return effects

    def _comma_continues_effects(self) -> bool:
        """Whether the current comma, if any, starts another effect name."""
        name = self._peek(1)
        if name.type is TokenType.THROW:
            return True  # reported as the removed effect
        if name.type is not TokenType.IDENTIFIER:
            return False
        # `with io, name: T` starts a parameter or field. A lambda's parameter
        # may stand without a type: `fn(f: () -> Int with io, x)`.
        if self._peek(2).type is TokenType.COLON:
            return False
        return not self._in_lambda_params or name.value in VALID_EFFECTS

    def _parse_function_def(self, is_async: bool = False) -> FunctionDef:
        raise NotImplementedError
