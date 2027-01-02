"""
Geno Parser: forms of other languages
=====================================

Contains ForeignSyntaxMixin. Each method is called where the parser cannot go
on, recognizes what the author wrote in another language, and reports how Geno
writes it. The error has a fix where the rewrite means the same.
"""

from __future__ import annotations

from collections.abc import Sequence

from .ast_nodes import (
    BooleanLiteral,
    CallArg,
    ConstructorCall,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FloatLiteral,
    FunctionCall,
    FunctionDef,
    Identifier,
    IndexAccess,
    IntegerLiteral,
    ListComprehension,
    ListLiteral,
    MapLiteral,
    MatchExpr,
    PropagateExpr,
    Statement,
    StringLiteral,
    TupleExpr,
    TypeIdentifier,
    UnaryOp,
)
from .diagnostics import ErrorCode, Fix, TextEdit, insert_fix, replace_fix
from .lexer import LAMBDA_CONTEXTS
from .parser_base import _STATEMENT_ENDS, _VALUE_STARTS, ParseError, ParserBase
from .tokens import SourceLocation, Token, TokenType, token_type_to_str

# Tokens after which a whole value starts: nothing before it binds to it.
_VALUE_CONTEXTS = LAMBDA_CONTEXTS | {
    TokenType.AND,
    TokenType.DO,
    TokenType.ELSE,
    TokenType.IF,
    TokenType.IN,
    TokenType.LBRACE,
    TokenType.NOT,
    TokenType.OR,
    TokenType.QUESTION,
    TokenType.THEN,
    TokenType.WHILE,
}

_BUILTIN_CONSTRUCTORS = frozenset(
    {
        ("Option", "None"),
        ("Option", "Some"),
        ("Result", "Err"),
        ("Result", "Ok"),
    }
)

# Tokens after a list after which `[0] + xs` in its place needs parentheses.
_POSTFIX_STARTS = frozenset(
    {TokenType.DOT, TokenType.LBRACKET, TokenType.LPAREN, TokenType.QUESTION}
)

_DEFINITION_STARTS = frozenset(
    {
        TokenType.ASYNC,
        TokenType.EXPORT,
        TokenType.FUNC,
        TokenType.IMPL,
        TokenType.IMPORT,
        TokenType.TEST,
        TokenType.TRAIT,
        TokenType.TYPE,
    }
)

# Statements, which the body after a lambda's `->` cannot be.
_STATEMENT_STARTS = frozenset(
    {
        TokenType.ASSERT,
        TokenType.BREAK,
        TokenType.CONTINUE,
        TokenType.FOR,
        TokenType.LET,
        TokenType.RETURN,
        TokenType.VAR,
        TokenType.WHILE,
    }
)

_LITERALS = (BooleanLiteral, FloatLiteral, IntegerLiteral, StringLiteral)
_POSTFIX_VALUES = (FieldAccess, FunctionCall, Identifier, IndexAccess)


def _is_plain(value: Expression) -> bool:
    """Whether evaluating ``value`` calls nothing, so it may move or go unused."""
    if isinstance(value, FieldAccess):
        return _is_plain(value.target)
    if isinstance(value, UnaryOp):
        return value.operator == "-" and isinstance(value.operand, _LITERALS)
    if isinstance(value, ListLiteral | TupleExpr):
        return all(map(_is_plain, value.elements))
    if isinstance(value, ConstructorCall):
        return all(map(_is_plain, value.arguments))
    if isinstance(value, MapLiteral):
        return not value.entries
    return isinstance(value, (*_LITERALS, Identifier, TypeIdentifier))


def _edit(start: SourceLocation, end: SourceLocation, text: str) -> TextEdit:
    return TextEdit(start.line, start.column, end.line, end.column, text)


class ForeignSyntaxMixin(ParserBase):
    """Mixin reporting syntax of other languages."""

    def _form_error(
        self,
        message: str,
        location: SourceLocation,
        fixes: tuple[Fix, ...] = (),
    ) -> ParseError:
        return ParseError(message, location, ErrorCode.PARSE_INVALID_SYNTAX, fixes)

    def _last_end(self) -> SourceLocation | None:
        """Where the token before the current one ends."""
        return self._token_source_end(self.tokens[self.pos - 1])

    def _stands_alone(self, start: int) -> bool:
        """Whether a value that starts at token ``start`` is no operand."""
        before = self.tokens[start - 1]
        return (
            before.type in _VALUE_CONTEXTS
            or before.location.line < self.tokens[start].location.line
        )

    def _rewritten(
        self,
        title: str,
        start: SourceLocation,
        end: SourceLocation | None,
        *edits: TextEdit,
    ) -> tuple[Fix, ...]:
        """A fix with ``edits``; none when ``start`` to ``end`` has a comment."""
        if end is None or self._contains_comment(start, end):
            return ()
        return (Fix(title, edits),)

    def _reject_if_guard(self) -> None:
        """``| Some(v) if v > 0 ->`` (Python, Rust, Scala)."""
        if self._current_type is not TokenType.IF:
            return
        guard = self._current().location
        raise self._form_error(
            "Geno writes a condition on an arm with 'when', not 'if'",
            guard,
            (replace_fix(guard, "if", "when"),),
        )

    def _reject_assigned_name(self, form: str) -> None:
        """``f(a=1)`` (Python, Kotlin), at the ``=``; ``form`` shows Geno's."""
        name = self.tokens[self.pos - 1]
        before = self.tokens[self.pos - 2].type
        if (
            self._current_type is not TokenType.ASSIGN
            or name.type is not TokenType.IDENTIFIER
            or before not in (TokenType.LPAREN, TokenType.COMMA)
        ):
            return
        assign = self._current().location
        start, value = self._token_end(name), self._token_start(self._peek(1))
        fixes = self._rewritten(
            f"Write '{name.value}:'", start, value, _edit(start, value, ": ")
        ) or (replace_fix(assign, "=", ":"),)
        raise self._form_error(
            f"Geno writes ':' after a name here, not '=', as in "
            f"{form.format(name.value)}",
            assign,
            fixes,
        )

    def _reject_bare_update(self, start: int) -> None:
        """``p with { x: 3 }`` (C#) or ``p with x: 3``, at the ``with``.

        ``p`` starts at token ``start``; ``{ p with x = 3 }`` is reported as a
        whole (``_reject_braced_record_update``).
        """
        opening = 1 if self._peek(1).type is TokenType.LBRACE else 0
        name, sign = self._peek(1 + opening), self._peek(2 + opening)
        if (
            name.type is not TokenType.IDENTIFIER
            or sign.type not in (TokenType.ASSIGN, TokenType.COLON)
            or self._peek(1).location.line != self._current().location.line
            or self.tokens[start - 1].type is TokenType.LBRACE
        ):
            return
        message = (
            "Geno writes a record update with parentheses, as in "
            f"value with ({name.value}: ...)"
        )
        location = self._current().location
        self._advance()
        begin = self._current().location
        if opening:
            self._advance()
            fields, _base, close = self._parse_braced_fields()
            updates = self._field_list(fields)
            fixes = self._rewrite_fix(
                "Write it with 'with (...)'",
                begin,
                close,
                None if updates is None else f"({updates})",
            )
            raise self._form_error(message, location, fixes)
        self._advance()
        self._advance()
        value = self._token_start(self._current())
        self._parse_expression()
        end = self._last_end()
        fixes = ()
        if end is not None and not self._check(TokenType.COMMA):
            fixes = self._rewritten(
                "Write it with 'with (...)'",
                begin,
                value,
                _edit(begin, value, f"({name.value}: "),
                _edit(end, end, ")"),
            )
        raise self._form_error(message, location, fixes)

    def _reject_tuple_after_value(self) -> None:
        """``(a, b) = (b, a)`` below ``var b = 2``, where its ``(a, b)`` was
        read as the arguments of a call of ``2``. At the ``=``."""
        last = self.pos - 1
        if (
            self._current_type is not TokenType.ASSIGN
            or self.tokens[last].type is not TokenType.RPAREN
        ):
            return
        opener = self._open_bracket(last)
        if opener is None or self._line_start(opener) is not self.tokens[opener]:
            return
        position = self.pos
        self._restore_postfix_position(opener)
        targets = self._parse_expression()
        if self.pos == position:
            self._reject_tuple_assignment(opener, targets)
        self._restore_postfix_position(position)

    def _reject_tuple_assignment(self, start: int, first: Expression) -> None:
        """``(a, b) = (b, a)`` and ``a, b = b, a`` (Python, Go, Ruby).

        ``first`` is the expression that starts the statement at token
        ``start``; the current token is the ``=`` or the ``,`` after it.
        """
        position = self.pos
        targets = [first]
        if isinstance(first, TupleExpr) and self._check(TokenType.ASSIGN):
            targets = list(first.elements)
        try:
            while self._match(TokenType.COMMA):
                targets.append(self._parse_expression())
        except ParseError:
            targets = []
        assign = self._current()
        if (
            len(targets) < 2
            or assign.type is not TokenType.ASSIGN
            or assign.location.line != self.tokens[position].location.line
        ):
            self._restore_postfix_position(position)
            return
        self._advance()
        value_start = self._token_start(self._current())
        self._parse_expression()
        several = self._check(TokenType.COMMA)
        while self._match(TokenType.COMMA):
            self._parse_expression()
        end = self._last_end()
        value = None if end is None else self._source_between(value_start, end)
        if several and value is not None:
            value = f"({value})"
        raise self._form_error(
            "Geno assigns to one variable at a time. Put the new values in new "
            "variables first, as in let (x, y) = (b, a), and then assign each one. "
            "To declare several variables at once write var (a, b) = ...",
            assign.location,
            self._one_by_one_fix(start, targets, value, end),
        )

    def _one_by_one_fix(
        self,
        start: int,
        targets: Sequence[Expression],
        value: str | None,
        end: SourceLocation | None,
    ) -> tuple[Fix, ...]:
        """Write ``a, b = b, a`` as a ``let`` and one assignment for each name.

        Where the function has none of the names yet, as ``var (a, b) = ...``.
        """
        first = self.tokens[start]
        after = self._current()
        if (
            value is None
            or end is None
            or self._source_lines is None
            or self._line_start(start) is not first
            or (after.location.line == end.line and after.type not in _STATEMENT_ENDS)
            or not all(isinstance(target, _POSTFIX_VALUES) for target in targets)
            or any(isinstance(target, FunctionCall) for target in targets)
        ):
            return ()
        begin = self._token_start(first)
        names = [
            target.name if isinstance(target, Identifier) else "" for target in targets
        ]
        outer = self._enclosing_function() or 0
        known = {
            token.value
            for token in self.tokens[outer:start]
            if token.type is TokenType.IDENTIFIER
        }
        if all(names) and not known & set(names):
            if len(set(names)) < len(names):
                return ()
            text = f"var ({', '.join(names)}) = {value}"
            return self._rewritten(
                f"Declare with 'var ({', '.join(names)})'",
                begin,
                end,
                _edit(begin, end, text),
            )
        sources = self._target_sources(start, len(targets))
        if sources is None:
            return ()
        fresh: list[str] = []
        for name in names:
            fresh.append(self._unused_name(f"new_{name or 'value'}", fresh))
        indent = self._source_lines[begin.line - 1][: begin.column - 1]
        lines = [f"let ({', '.join(fresh)}) = {value}"]
        lines += [
            f"{target} = {new}" for target, new in zip(sources, fresh, strict=True)
        ]
        return self._rewritten(
            "Assign one at a time",
            begin,
            end,
            _edit(begin, end, f"\n{indent}".join(lines)),
        )

    def _target_sources(self, start: int, count: int) -> list[str] | None:
        """The text of each target of the tuple assignment at token ``start``."""
        position = self.pos
        self._restore_postfix_position(start)
        sources: list[str] = []
        try:
            if self._at_target_list():
                self._advance()
            for _target in range(count):
                begin = self._token_start(self._current())
                self._parse_expression()
                end = self._last_end()
                text = None if end is None else self._source_between(begin, end)
                if text is None:
                    return None
                sources.append(text)
                self._match(TokenType.COMMA)
        finally:
            self._restore_postfix_position(position)
        return sources

    def _at_target_list(self) -> bool:
        """Whether the `(` at the current token closes right before an ``=``."""
        depth = 0
        offset = 0
        while True:
            token = self._peek(offset)
            if token.type is TokenType.LPAREN:
                depth += 1
            elif token.type is TokenType.RPAREN:
                depth -= 1
            if depth == 0 or token.type is TokenType.EOF:
                return offset > 0 and self._peek(offset + 1).type is TokenType.ASSIGN
            offset += 1

    def _unused_name(self, name: str, taken: Sequence[str] = ()) -> str:
        """``name``, or ``name`` with a number when the file uses it."""
        candidate = name
        number = 2
        while candidate in self._loop_binding_reserved or candidate in taken:
            candidate = f"{name}{number}"
            number += 1
        return candidate

    def _reject_coalesce(self, start: int | None) -> None:
        """``m.get(k) ?? 0`` (JavaScript, C#, Swift), at the first ``?``."""
        following = self._peek(2)
        if (
            not self._at_double(TokenType.QUESTION, 0)
            or following.location.line != self._current().location.line
            or not (
                following.type in _VALUE_STARTS
                or (following.type, self._peek(3).type)
                in (
                    (TokenType.LBRACKET, TokenType.RBRACKET),
                    (TokenType.LBRACE, TokenType.RBRACE),
                )
            )
        ):
            return
        operator = self._current().location
        value_end = self._last_end()
        self._advance()
        self._advance()
        default_start = self._token_start(self._current())
        default = self._parse_expression()
        end = self._last_end()
        fixes: tuple[Fix, ...] = ()
        if (
            start is not None
            and value_end is not None
            and end is not None
            and self._stands_alone(start)
            and _is_plain(default)
        ):
            fixes = self._rewritten(
                "Write '.unwrap_or(...)'",
                value_end,
                end,
                _edit(value_end, default_start, ".unwrap_or("),
                _edit(end, end, ")"),
            )
        raise self._form_error(
            "Geno has no '??': the value of an Option, or a default, is "
            "value.unwrap_or(default)",
            operator,
            fixes,
        )

    def _at_spread(self) -> bool:
        """``...xs`` (JavaScript) or ``*xs`` (Python) where a value starts."""
        return self._current_type is TokenType.STAR or (
            self._current_type is TokenType.DOT
            and self._peek(1).type is TokenType.DOT
            and self._peek(2).type is TokenType.DOT
        )

    def _reject_spread(self) -> None:
        """``[0, ...xs]``, ``[*xs, 0]``, ``{"a": 1, ...m}`` or ``f(...xs)``."""
        if not self._at_spread():
            return
        sign = "*" if self._check(TokenType.STAR) else "..."
        spread = self._current().location
        opener = self._open_bracket(self.pos)
        kind = None if opener is None else self.tokens[opener].type
        if opener is None or kind is TokenType.LBRACE:
            message = (
                f"Geno has no '{sign}': the entries of two maps together are "
                "a.merge(b), where b replaces the keys that both have"
            )
            if opener is None:
                return
            raise self._form_error(message, spread)
        if kind is TokenType.LPAREN:
            raise self._form_error(
                f"Geno has no '{sign}' before an argument: pass the list itself, or "
                "each value as an argument of its own",
                spread,
            )
        raise self._form_error(
            f"Geno has no '{sign}' in a list: join lists with '+', as in [0] + xs",
            spread,
            self._joined_lists_fix(opener),
        )

    def _open_bracket(self, position: int) -> int | None:
        """The index of the bracket open around the token at ``position``."""
        depth = 0
        for index in range(position - 1, -1, -1):
            kind = self.tokens[index].type
            if kind in (TokenType.RPAREN, TokenType.RBRACKET, TokenType.RBRACE):
                depth += 1
            elif kind in (TokenType.LPAREN, TokenType.LBRACKET, TokenType.LBRACE):
                if depth == 0:
                    return index
                depth -= 1
        return None

    def _joined_lists_fix(self, opener: int) -> tuple[Fix, ...]:
        """Write the list at token ``opener``, which has spreads, with ``+``."""
        self._restore_postfix_position(opener + 1)
        parts: list[str] = []
        written: list[str] = []
        while True:
            spread = self._at_spread()
            if spread:
                for _sign in range(1 if self._check(TokenType.STAR) else 3):
                    self._advance()
            begin = self._token_start(self._current())
            value = self._parse_expression()
            end = self._last_end()
            text = None if end is None else self._source_between(begin, end)
            if text is None:
                return ()
            if not spread:
                written.append(text)
            else:
                if written:
                    parts.append(f"[{', '.join(written)}]")
                    written = []
                simple = isinstance(value, (*_POSTFIX_VALUES, ListLiteral))
                parts.append(text if simple else f"({text})")
            if not self._match(TokenType.COMMA) or self._check(TokenType.RBRACKET):
                break
        if not self._check(TokenType.RBRACKET):
            return ()
        if written:
            parts.append(f"[{', '.join(written)}]")
        close = self._advance()
        if len(parts) == 1:
            # Only a List can be joined: the copy of a Vec is not the Vec.
            parts.insert(0, "[]")
        joined = " + ".join(parts)
        if not self._stands_alone(opener) or (
            self._current_type in _POSTFIX_STARTS
            and self._current().location.line == close.location.line
        ):
            joined = f"({joined})"
        return self._rewrite_fix(
            f"Write '{joined}'", self.tokens[opener].location, close, joined
        )

    def _reject_spread_in_map(
        self, opening: SourceLocation, target: str | None
    ) -> None:
        """``{ ...m, "b": 2 }`` after the ``,``: a map, not a record's fields."""
        if self._check(TokenType.IDENTIFIER, TokenType.RBRACE):
            return
        fixes: tuple[Fix, ...] = ()
        if target is not None and not self._at_spread():
            begin = self._token_start(self._current())
            while not self._check(TokenType.RBRACE):
                self._parse_expression()
                self._expect(TokenType.COLON)
                self._parse_expression()
                if not self._match(TokenType.COMMA):
                    break
            close = self._expect(TokenType.RBRACE)
            entries = self._source_between(begin, close.location)
            if entries is not None:
                fixes = self._rewrite_fix(
                    "Write it with '.merge(...)'",
                    opening,
                    close,
                    f"{target.strip()}.merge({{{entries.strip()}}})",
                )
        raise self._form_error(
            "Geno has no '...' in a map: the entries of two maps together are "
            'a.merge(b), as in m.merge({"key": value})',
            opening,
            fixes,
        )

    def _reject_while_let(self) -> None:
        """``while let Some(x) = next() do`` (Rust), at the ``let``."""
        if not self._check(TokenType.LET):
            return
        opener = self.pos - 1
        try:
            fixes = self._while_let_fix(opener)
        except ParseError:
            fixes = ()
        raise self._form_error(
            "Geno has no 'while let': write 'while true do' and, inside it, "
            "'if let Some(x) = value then ... else break end if'",
            self.tokens[opener].location,
            fixes,
        )

    def _while_let_fix(self, opener: int) -> tuple[Fix, ...]:
        """Move the ``let`` of the ``while`` at token ``opener`` into the loop."""
        begin = self.tokens[opener].location
        self._advance()
        pattern = self._current().location
        self._parse_arm_patterns()
        self._expect(TokenType.ASSIGN)
        self._parse_expression()
        do = self._expect(TokenType.DO)
        body = self.pos
        self._parse_statement_list()
        last = self.pos
        end = self._expect(TokenType.END).location
        self._expect(TokenType.WHILE)
        lines = self._source_lines
        if (
            lines is None
            or self._line_start(opener) is not self.tokens[opener]
            or self._line_start(last) is not self.tokens[last]
            or self._contains_comment(begin, self._token_start(do))
        ):
            return ()
        indent = lines[begin.line - 1][: begin.column - 1]
        edits = [
            _edit(begin, pattern, f"while true do\n{indent}  if let "),
            _edit(do.location, self._token_end_of_word(do), "then"),
        ]
        for index in range(body, last):
            if self._line_start(index) is self.tokens[index]:
                at = self._token_start(self.tokens[index])
                edits.append(_edit(at, at, "  "))
        closing = ["  else", "    break", "  end if", ""]
        edits.append(_edit(end, end, f"\n{indent}".join(closing)))
        return (Fix("Write 'while true' with 'if let'", tuple(edits)),)

    @staticmethod
    def _token_end_of_word(token: Token) -> SourceLocation:
        at = token.location
        width = len(str(token.value))
        return SourceLocation(at.line, at.column + width, at.filename)

    def _reject_braced_comprehension(self, opening: int, colon: Token | None) -> None:
        """``{k: 0 for k in xs}`` and ``{k for k in xs}`` (Python).

        At the ``for``; ``colon`` is the one after the key, if there is one.
        """
        if not self._check(TokenType.FOR):
            return
        entry_end = self._last_end()
        begin = self.tokens[opening].location
        loop = self._advance().location
        self._parse_loop_binding()
        self._expect(TokenType.IN)
        self._parse_expression()
        if self._match(TokenType.IF):
            self._parse_expression()
        close = self._expect(TokenType.RBRACE).location
        after_open = SourceLocation(begin.line, begin.column + 1, begin.filename)
        after_close = SourceLocation(close.line, close.column + 1, close.filename)
        fixes: tuple[Fix, ...] = ()
        if colon is None:
            call = "set_from_list([x for x in xs])"
            message = f"Geno has no set comprehension: write {call}"
            fixes = self._rewritten(
                "Write 'set_from_list([...])'",
                begin,
                after_close,
                _edit(begin, after_open, "set_from_list(["),
                _edit(close, after_close, "])"),
            )
        else:
            call = "map_from_list([(key, value) for x in xs])"
            message = f"Geno has no map comprehension: write {call}"
            at = colon.location
            after_colon = SourceLocation(at.line, at.column + 1, at.filename)
            if entry_end is not None:
                fixes = self._rewritten(
                    "Write 'map_from_list([...])'",
                    begin,
                    after_close,
                    _edit(begin, after_open, "map_from_list([("),
                    _edit(at, after_colon, ","),
                    _edit(entry_end, entry_end, ")"),
                    _edit(close, after_close, "])"),
                )
        raise self._form_error(message, loop, fixes)

    def _reject_qualified_name(self) -> None:
        """``Shapes.Circle(1.0)``, ``Shape.Circle(1.0)`` and ``Math.PI``.

        At the capitalized name after the ``.``, which comes after a module, a
        type or a value.
        """
        member, prefix = self._current(), self.tokens[self.pos - 2]
        if member.type is not TokenType.TYPE_IDENTIFIER:
            return
        name = member.value
        if prefix.type is not TokenType.TYPE_IDENTIFIER:
            raise ParseError(
                "After '.' comes a field or a method, whose name starts with a "
                f"small letter: got '{name}'",
                member.location,
                ErrorCode.PARSE_EXPECTED_TOKEN,
            )
        if prefix.value == "Math" and name in ("E", "PI"):
            called = self._peek(1).type is TokenType.LPAREN
            text = name.lower() if called else f"{name.lower()}()"
            raise self._form_error(
                f"Geno writes Math.{name.lower()}(), not Math.{name}",
                member.location,
                (replace_fix(member.location, name, text),),
            )
        drop = _edit(prefix.location, member.location, "")
        drop_fix = (Fix(f"Write '{name}'", (drop,)),)
        owners = self._types_that_name(name)
        if owners or (prefix.value, name) in _BUILTIN_CONSTRUCTORS:
            raise self._form_error(
                f"A constructor is written without its type: {name}, not "
                f"{prefix.value}.{name}",
                member.location,
                drop_fix if owners in ([], [prefix.value]) else (),
            )
        module, edits = self._import_edits(prefix.value, name)
        message = "A type or constructor is written without its module: "
        if edits == ():
            message += f"{name}, not {prefix.value}.{name}"
        else:
            message += f"import {module} ({name}), then write {name}"
        raise self._form_error(
            message,
            member.location,
            () if edits is None else (Fix(f"Write '{name}'", (*edits, drop)),),
        )

    def _types_that_name(self, name: str) -> list[str]:
        """The types of this file whose definition has ``name`` in it."""
        owners: list[str] = []
        owner: str | None = None
        for index, token in enumerate(self.tokens):
            if token.type in _DEFINITION_STARTS:
                following = self.tokens[index + 1]
                is_type = token.type is TokenType.TYPE and (
                    following.type is TokenType.TYPE_IDENTIFIER
                )
                owner = following.value if is_type else None
            elif owner and token.type is TokenType.TYPE_IDENTIFIER:
                if token.value == name and owner not in owners:
                    owners.append(owner)
        return owners

    def _import_edits(
        self, prefix: str, name: str
    ) -> tuple[str, tuple[TextEdit, ...] | None]:
        """The module that ``prefix`` names, and the edits that import ``name``
        from it; None where the file does not say which module that is."""
        tokens = self.tokens
        imports = [
            index
            for index, token in enumerate(tokens[:-3])
            if token.type is TokenType.IMPORT
        ]
        module = prefix
        found: tuple[TextEdit, ...] | None = None
        for index in imports:
            path, word, alias = tokens[index + 1 : index + 4]
            if word.value == "as" and alias.value == prefix:
                module = str(path.value)
                below = SourceLocation(path.location.line + 1, 1, "")
                found = (_edit(below, below, f"import {module} ({name})\n"),)
            elif path.value == prefix and word.type is not TokenType.LPAREN:
                found = () if word.value != "as" else found
        for index in imports:
            if tokens[index + 2].type is not TokenType.LPAREN:
                continue
            close = index + 3
            while tokens[close].type not in (TokenType.RPAREN, TokenType.EOF):
                close += 1
            same = tokens[index + 1].value == module
            if any(item.value == name for item in tokens[index + 3 : close]):
                return module, () if same else None
            if same and found != ():
                last = close - (2 if tokens[close - 1].type is TokenType.COMMA else 1)
                end = self._token_end(tokens[last])
                found = (_edit(end, end, f", {name}"),)
        return module, found

    def _reject_generator(self, element: CallArg) -> None:
        """``sum(x * 2 for x in xs)`` (Python), at the ``for``."""
        begin, loop = element._start, self._advance().location
        self._parse_loop_binding()
        self._expect(TokenType.IN)
        self._parse_expression()
        if self._match(TokenType.IF):
            self._parse_expression()
        end = self._last_end()
        fixes: tuple[Fix, ...] = ()
        if begin is not None and end is not None and self._check(TokenType.RPAREN):
            fixes = (insert_fix("Write a list", [(begin, "["), (end, "]")]),)
        raise self._form_error(
            "A comprehension is a list, in brackets: [x * 2 for x in xs]", loop, fixes
        )

    def _joined_text_fix(
        self, callee: FieldAccess, call: FunctionCall, start: int
    ) -> tuple[Fix, ...]:
        """``", ".join(xs)`` (Python) as ``xs.join(", ")``, for the error the
        checker gives; the call starts at token ``start`` and has been read."""
        begin, end = self._token_start(self.tokens[start]), call._end
        name = callee.name_location
        if (
            len(call.arguments) != 1
            or not _is_plain(callee.target)
            or end is None
            or name is None
        ):
            return ()
        argument = call.arguments[0]
        close = self.tokens[self.pos - 1].location
        separator = self._source_between(begin, name)
        if argument._start is None or separator is None:
            return ()
        text = self._source_between(argument._start, close)
        if text is None:
            return ()
        text = text.strip().rstrip(",")
        if not isinstance(
            argument.value, (*_POSTFIX_VALUES, ListComprehension, ListLiteral)
        ):
            text = f"({text})"
        text = f"{text}.join({separator.strip().rstrip('.').rstrip()})"
        return self._rewritten(f"Write '{text}'", begin, end, _edit(begin, end, text))

    def _reject_is(self, left: Expression, start: int) -> None:
        """``x is None`` and ``x is not None`` (Python), at the ``is``.

        ``left`` is the operand that starts at token ``start``.
        """
        word = self._current().location
        negated = self._peek(1).type is TokenType.NOT
        operand = self._peek(2 if negated else 1)
        if operand.location.line != word.line or operand.type not in _VALUE_STARTS:
            return
        written = "is not" if negated else "is"
        if operand.type is TokenType.TYPE_IDENTIFIER and operand.value == "None":
            method = "is_some" if negated else "is_none"
            value_end = self._last_end()
            fixes: tuple[Fix, ...] = ()
            if (
                value_end is not None
                and isinstance(left, (*_POSTFIX_VALUES, PropagateExpr))
                and self._stands_alone(start)
            ):
                end = self._token_end(operand)
                fixes = self._rewritten(
                    f"Write '.{method}()'",
                    value_end,
                    end,
                    _edit(value_end, end, f".{method}()"),
                )
            raise self._form_error(
                f"Geno writes value.{method}(), not 'value {written} None'",
                word,
                fixes,
            )
        sign = "!=" if negated else "=="
        fixes = ()
        if operand.type is not TokenType.IDENTIFIER:
            at = self._token_start(operand)
            fixes = self._rewritten(
                f"Change '{written}' to '{sign}'", word, at, _edit(word, at, f"{sign} ")
            )
        raise self._form_error(
            f"Geno compares with '{sign}', not '{written}'", word, fixes
        )

    def _enclosing_function(self) -> int | None:
        """The index of the ``func`` whose body holds the current token."""
        self._open_declaration(TokenType.FUNC)  # Reads the declarations.
        closed = 0
        for index in reversed((self._declarations or {}).get(TokenType.FUNC, [])):
            if index >= self.pos:
                continue
            if self.tokens[index - 1].type is TokenType.END and index > 0:
                closed += 1
            elif closed:
                closed -= 1
            else:
                return index
        return None

    def _reject_unclosed_block(self) -> None:
        """A definition or ``@`` that lines up with the ``func`` around it: the
        function, or a block in it, has no ``end``."""
        outer = self._enclosing_function()
        here = self._current()
        if (
            outer is None
            or self._line_start(self.pos) is not here
            or not self._lines_up(self.pos, outer)
        ):
            return
        inner = self._open_blocks[-1] if self._open_blocks else outer
        word = token_type_to_str(self.tokens[inner].type).strip("'")
        raise ParseError(
            f"The '{word}' on line {self.tokens[inner].location.line} has no "
            f"'end {word}': write it before this '{here.value}'",
            here.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            self._insert_end_fix(word, inner, self.pos),
        )

    def _reject_inner_definition(self) -> Statement | None:
        """``func``, ``type`` and the like in a function's body.

        An inner function (Python, JavaScript) is reported and read to its
        end, so that its ``end func`` does not close the function around it.
        """
        if self._current_type not in _DEFINITION_STARTS:
            return None
        self._reject_unclosed_block()
        here = self._current()
        is_async = here.type is TokenType.ASYNC
        func = self._peek(1) if is_async else here
        if func.type is not TokenType.FUNC:
            raise self._form_error(
                f"'{here.value}' starts a definition, which goes outside every "
                "function",
                here.location,
            )
        if is_async:
            self._advance()
        begin = self.pos
        name = self._peek(1)
        shown = name.value if name.type is TokenType.IDENTIFIER else "name"
        message = (
            f"A function cannot be declared inside another: move '{shown}' out of it"
        )
        error = self._form_error(message, here.location)
        try:
            function = self._parse_function_def(is_async)
        except ParseError:
            raise error from None
        if self._missing_return_types and (
            self._missing_return_types[-1][1] is function.return_type
        ):
            # A lambda has none; as a function of its own it will be told.
            self.errors.remove(self._missing_return_types.pop()[0])
        last = self.pos - 1
        if self.tokens[last].type is not TokenType.FUNC:
            last -= 1  # `end func name`
        if not is_async and not any(
            token.type is TokenType.IDENTIFIER and token.value == function.name
            for token in self.tokens[begin + 2 : last]
        ):
            # A lambda has no name to call itself by.
            error = self._form_error(
                f"{message}, or write let {shown} = fn(x: Int) do ... end fn",
                here.location,
                self._local_lambda_fix(begin, last, function),
            )
        self._record_error(error)
        return ExpressionStatement(
            location=here.location,
            expression=TupleExpr(location=here.location, elements=[]),
        )

    def _local_lambda_fix(
        self, begin: int, last: int, function: FunctionDef
    ) -> tuple[Fix, ...]:
        """Write the inner function between the ``func`` tokens ``begin`` and
        ``last`` as a lambda with a name."""
        tokens = self.tokens
        specs = function.specs
        if (
            tokens[begin + 2].type is not TokenType.LPAREN
            or specs.examples
            or specs.requires
            or specs.ensures
            or function.effects
        ):
            return ()
        position = self.pos
        close = begin + 2
        depth = 1
        while depth:
            close += 1
            depth += {TokenType.LPAREN: 1, TokenType.RPAREN: -1}.get(
                tokens[close].type, 0
            )
        after_params = type_end = self._token_end(tokens[close])
        if tokens[close + 1].type is TokenType.ARROW:
            self._restore_postfix_position(close + 2)
            self._parse_type()
            type_end = self._last_end() or after_params
            self._restore_postfix_position(position)
        start, params = tokens[begin].location, tokens[begin + 2].location
        closing = tokens[last].location
        end = self._last_end()
        if end is None or type_end.line != after_params.line:
            return ()
        return (
            Fix(
                f"Write 'let {function.name} = fn(...) do'",
                (
                    _edit(start, params, f"let {function.name} = fn"),
                    _edit(after_params, type_end, " do"),
                    _edit(closing, end, "fn"),
                ),
            ),
        )

    def _repetition_fix(
        self, left: Expression, right: Expression, start: int, operator: int
    ) -> tuple[Fix, ...]:
        """``"-" * 30`` and ``[0] * n`` (Python), for the error the checker gives.

        ``start`` is the left operand's first token, ``operator`` the ``*``;
        the right operand has just been read.
        """
        begin = self._token_start(self.tokens[start])
        left_end = self._token_source_end(self.tokens[operator - 1])
        right_start = self._token_start(self.tokens[operator + 1])
        end = self._last_end()
        if left_end is None or end is None:
            return ()
        value = self._source_between(begin, left_end)
        count = self._source_between(right_start, end)
        if (
            count is not None
            and self.tokens[operator + 1].type is TokenType.LPAREN
            and self._open_bracket(self.pos - 1) == operator + 1
        ):
            count = count[1:-1]
        if isinstance(right, (StringLiteral, ListLiteral)):
            left, right = right, left
            value, count = count, value
        if value is None or count is None:
            return ()
        if isinstance(left, StringLiteral) and isinstance(right, IntegerLiteral):
            text = f"{value}.repeat({count})"
        elif (
            isinstance(left, ListLiteral)
            and len(left.elements) == 1
            and _is_plain(left.elements[0])
            and value.startswith("[")
        ):
            inner = value[1:-1].strip().rstrip(",")
            text = f"[{inner} for {self._unused_name('i')} in range({count})]"
        else:
            return ()
        return self._rewritten(f"Write '{text}'", begin, end, _edit(begin, end, text))

    def _reject_conditional_expression(self, start: int) -> None:
        """``a if c else b`` (Python), at the ``if`` after the value that starts
        at token ``start``."""
        word = self._current().location
        if word.line != self.tokens[self.pos - 1].location.line:
            return
        marker = self._line_reaches(
            1, (TokenType.ELSE, TokenType.THEN, TokenType.FOR, TokenType.DO)
        )
        if marker is None or marker.type is not TokenType.ELSE:
            return
        begin = self._token_start(self.tokens[start])
        value = self._source_between(begin, word)
        self._advance()
        condition_start = self._token_start(self._current())
        self._parse_expression()
        condition_end = self._current().location
        fixes: tuple[Fix, ...] = ()
        if self._match(TokenType.ELSE):
            other_start = self._token_start(self._current())
            chain = self._check(TokenType.IF)
            last = self._parse_expression()
            end = self._last_end()
            condition = self._source_between(condition_start, condition_end)
            other = None if end is None else self._source_between(other_start, end)
            if value and condition and other and end is not None:
                text = f"if {condition.strip()} then {value.strip()} else {other}"
                if not (chain and isinstance(last, MatchExpr)):
                    text += " end if"  # An `else if` chain has one.
                fixes = self._rewritten(
                    "Write 'if ... then ... else ... end if'",
                    begin,
                    end,
                    _edit(begin, end, text),
                )
        raise self._form_error(
            "Geno writes the condition first: if condition then a else b end if",
            word,
            fixes,
        )

    def _reject_lambda_without_fn(self) -> None:
        """``let f = x -> x + 1`` or ``(x, y) -> x + y``, at the ``->``."""
        if self._current_type is not TokenType.ARROW:
            return
        start = self.pos - 1
        if self.tokens[start].type is TokenType.RPAREN:
            opener = self._open_bracket(start)
            if opener is None:
                return
            start = opener
        if self.tokens[start - 1].type in LAMBDA_CONTEXTS:
            self._reject_arrow_lambda(start)

    def _reject_typed_lambda_parameters(self, opener: int) -> None:
        """``(x: Int) -> x + 1``, at the ``:`` after the first name."""
        if (
            self._current_type is not TokenType.COLON
            or self.tokens[self.pos - 1].type is not TokenType.IDENTIFIER
        ):
            return
        depth = 1
        offset = 0
        while depth:
            token = self._peek(offset)
            if token.type is TokenType.EOF:
                return
            if token.type is TokenType.LPAREN:
                depth += 1
            elif token.type is TokenType.RPAREN:
                depth -= 1
            offset += 1
        if self._peek(offset).type is not TokenType.ARROW:
            return
        at = self._peek(offset).location
        begin = self.tokens[opener].location
        raise self._form_error(
            "Geno writes a lambda as fn(x) -> body",
            at,
            (insert_fix("Write fn(...)", [(begin, "fn")]),),
        )

    def _reject_statements_after_arrow(self) -> None:
        """``fn(x) -> let y = x``: after ``->`` a lambda has one expression."""
        if self._current_type not in _STATEMENT_STARTS:
            return
        arrow, first = self.tokens[self.pos - 1].location, self._current()
        after_arrow = SourceLocation(arrow.line, arrow.column + 2, arrow.filename)
        same_line = first.location.line == arrow.line
        if first.type is TokenType.RETURN and same_line:
            value = self._token_start(self._peek(1))
            fixes: tuple[Fix, ...] = ()
            if value.line == arrow.line:
                fixes = (Fix("Remove 'return'", (_edit(first.location, value, ""),)),)
            raise self._form_error(
                "The body after '->' is a value: leave out 'return'",
                first.location,
                fixes,
            )
        raise self._form_error(
            "After '->' a lambda has one expression. For statements write "
            "fn(...) do ... end fn",
            arrow,
            (Fix("Change '->' to 'do'", (_edit(arrow, after_arrow, "do"),)),)
            if self._lambda_end_follows()
            else (),
        )

    def _lambda_end_follows(self) -> bool:
        """Whether an ``end fn`` comes before the function around it ends."""
        offset = 0
        while True:
            token, word = self._peek(offset), self._peek(offset + 1)
            if token.type is TokenType.EOF:
                return False
            if token.type is TokenType.END and word.type in (
                TokenType.FN,
                TokenType.FUNC,
            ):
                return word.type is TokenType.FN
            offset += 1
