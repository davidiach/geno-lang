"""
Geno Parser — Statement parsing mixin
=======================================

Contains StatementParserMixin with all statement parsing methods.
"""

from __future__ import annotations

import copy
from typing import NamedTuple

from .ast_nodes import (
    SLICE_OPERATOR,
    AssertStatement,
    AssignStatement,
    BinaryOp,
    BooleanLiteral,
    BreakStatement,
    ConstructorPattern,
    ContinueStatement,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FieldAssignStatement,
    FloatLiteral,
    ForStatement,
    Identifier,
    IfStatement,
    IndexAccess,
    IndexAssignStatement,
    InferredType,
    IntegerLiteral,
    LetStatement,
    MatchArm,
    MatchStatement,
    Pattern,
    PatternDestructureStatement,
    ReturnStatement,
    Statement,
    StringLiteral,
    TupleDestructureStatement,
    TupleExpr,
    TypeAnnotation,
    UnaryOp,
    VarStatement,
    WhileStatement,
    WildcardPattern,
)
from .diagnostics import ErrorCode, Fix, TextEdit, replace_fix
from .execution_limits import check_front_end_deadline
from .misspellings import misspelled_keyword
from .parser_base import _BLOCK_KEYWORDS, _VALUE_STARTS, REMOVED_TRY, ParseError
from .parser_foreign import ForeignSyntaxMixin
from .tokens import SourceLocation, Token, TokenType


class _IfBranch(NamedTuple):
    """One `if` or `else if` of a chain, before its `else` is known."""

    location: SourceLocation
    patterns: list[Pattern] | None  # of an `if let`
    condition: Expression  # or the value an `if let` matches
    body: list[Statement]
    else_location: SourceLocation


# A value written as one token: `print x` becomes `print(x)`.
_ONE_WORD_VALUES = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.TYPE_IDENTIFIER,
        TokenType.INTEGER,
        TokenType.FLOAT,
        TokenType.STRING,
        TokenType.TRUE,
        TokenType.FALSE,
    }
)

# The keywords that start a statement or a specification and a value follows.
_VALUE_STATEMENTS = ("return", "throw", "assert", "requires", "ensures", "example")

# The keyword after a block's condition or value, and the ones it goes with.
_BLOCK_CLAUSES = {
    TokenType.THEN: ("if",),
    TokenType.DO: ("for", "while"),
    TokenType.WITH: ("match",),
}

# What can follow a statement on its line.
_STATEMENT_ENDS = frozenset(
    {
        TokenType.EOF,
        TokenType.SEMICOLON,
        TokenType.END,
        TokenType.ELSE,
        TokenType.BAR,
        TokenType.RBRACE,
    }
)


class StatementParserMixin(ForeignSyntaxMixin):
    """Mixin providing statement parsing methods for the Parser."""

    def _parse_statement_list(self) -> list[Statement]:
        """Parse statements until we hit a block terminator."""
        statements: list[Statement] = []
        start = self.pos
        # A block opened on this line (`do print(y) return y end fn`) may hold
        # several statements on it.
        opener_line = self.tokens[self.pos - 1].location.line if self.pos else 0
        while not self._check(
            TokenType.END, TokenType.ELSE, TokenType.BAR, TokenType.EOF
        ) and not (self._check(TokenType.RBRACE) and self._brace_closes_block()):
            if statements:
                value = getattr(statements[-1], "value", None)
                self._reject_assignment_to_decrement(value)
                if self._current().location.line != opener_line:
                    self._reject_second_statement_on_line(start)
            start = self.pos
            statements.append(self._parse_statement())
        return statements

    def _brace_closes_block(self) -> bool:
        """A ``}`` at a statement's start, on a line of its own or before ``else``.

        The caller then reports it where ``end`` belongs, with a fix.
        """
        brace = self._current()
        previous = self.tokens[self.pos - 1]
        following = self._peek(1)
        return previous.location.line < brace.location.line and (
            following.type in (TokenType.EOF, TokenType.ELSE)
            or following.location.line > brace.location.line
        )

    def _parenthesize_fix(self, name: Token, value: Token) -> tuple[Fix, ...]:
        """``print x`` -> ``print(x)`` when one token ends the line after the name."""
        following = self._peek(1)
        if following.type is not TokenType.EOF and (
            following.location.line == value.location.line
        ):
            return ()
        if value.type not in _ONE_WORD_VALUES:
            return ()
        end = self._token_source_end(value)
        name_end = self._token_end(name)
        if end is None or name_end.column >= value.location.column:
            return ()
        return (
            Fix(
                f"Write {name.value}(...)",
                (
                    TextEdit(
                        name_end.line,
                        name_end.column,
                        value.location.line,
                        value.location.column,
                        "(",
                    ),
                    TextEdit(end.line, end.column, end.line, end.column, ")"),
                ),
            ),
        )

    def _reject_second_statement_on_line(self, start: int) -> None:
        """Report a statement that starts on the line where the last one ended.

        ``print x`` parses as the function value ``print`` followed by a second
        statement ``x``, and ``return x y`` as ``return x`` and ``y``: both
        would check and do nothing visible. A name followed by one value is
        a call written without parentheses. It gets a fix when the name is
        a constructor (``Some x``) or the whole previous statement (``print x``).
        """
        previous = self.tokens[self.pos - 1]
        current = self._current()
        if current.location.line != previous.location.line:
            return
        self._reject_semicolon(own_line=True)
        self._reject_lambda_without_fn()
        self._reject_tuple_after_value()
        self._reject_misspelled_statement(start)
        if current.type is TokenType.IDENTIFIER and current.value == "as":
            # `x as Float` (Rust, TypeScript, Kotlin).
            raise ParseError(
                "Geno has no 'as' conversion: call a function, such as "
                "int_to_float(x), float_to_int(x), to_string(x) or parse_int(s)",
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        if previous.type in (TokenType.IDENTIFIER, TokenType.TYPE_IDENTIFIER):
            name = previous.value
            raise ParseError(
                f"Arguments go in parentheses: write {name}(...). Without them "
                f"'{name}' and what follows are two statements on one line",
                current.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                self._parenthesize_fix(previous, current)
                if previous.type is TokenType.TYPE_IDENTIFIER or start == self.pos - 1
                else (),
            )
        raise ParseError(
            "Each statement goes on its own line: this one starts on the line "
            "where the previous statement ended",
            current.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
        )

    def _reject_misspelled_statement(self, start: int) -> None:
        """``retrun x``, ``whlie c do``: the statement that started at ``start``
        is a misspelled keyword and the first part of what follows it."""
        current = self._current()
        one_word = start == self.pos - 1
        if one_word and current.type is TokenType.IF:
            self._reject_misspelled_keyword(start, ("else",))
        if one_word and current.type in _BLOCK_KEYWORDS:
            self._reject_misspelled_keyword(start, ("end",))
            return
        clause = self._line_reaches(0, _BLOCK_CLAUSES)
        # `whlie (c) do` starts as a call.
        if clause is not None and (
            one_word
            or (clause is current and self.tokens[start + 1].type is TokenType.LPAREN)
        ):
            self._reject_misspelled_keyword(
                start, _BLOCK_CLAUSES[clause.type], certain=True
            )
        if one_word:
            if current.type is TokenType.IDENTIFIER and self._peek(1).type in (
                TokenType.ASSIGN,
                TokenType.COLON,
            ):
                self._reject_misspelled_keyword(start, ("let", "var"))
            self._reject_misspelled_keyword(start, _VALUE_STATEMENTS)
        if misspelled_keyword(str(self.tokens[self.pos - 1].value), ("await",))[1]:
            self._reject_misspelled_keyword(self.pos - 1, ("await",))

    def _reject_elif(self) -> None:
        """``elif c:`` (Python), ``elsif c then`` (Ruby): Geno writes ``else if``.

        A variable or function may have the name: a condition starts with a
        token that cannot continue it, or ends with ``then`` or ``:``.
        """
        current = self._current()
        if current.type is not TokenType.IDENTIFIER or current.value not in (
            "elif",
            "elsif",
            "elseif",
        ):
            return
        following = self._peek(1)
        if following.location.line != current.location.line:
            return
        starts_condition = following.type in _VALUE_STARTS or (
            following.type is TokenType.NOT and self._peek(2).type is not TokenType.IN
        )
        if not starts_condition:
            offset = 1
            if following.type is TokenType.LET:
                # `elif let Some(x) = o then`: the `then` follows the value.
                assign = self._line_reaches(2, (TokenType.ASSIGN,))
                if assign is None:
                    return
                while self._peek(offset) is not assign:
                    offset += 1
                offset += 1
            # Stop at an `if`, whose `then` it would be.
            marker = self._line_reaches(
                offset, (TokenType.THEN, TokenType.COLON, TokenType.IF)
            )
            if marker is None or marker.type is TokenType.IF:
                return
        raise ParseError(
            f"Geno writes 'else if', not '{current.value}'",
            current.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (replace_fix(current.location, current.value, "else if"),),
        )

    def _reject_annotation_in_body(self) -> None:
        """``@untested("...")`` where an ``example`` goes, inside the function."""
        at, name = self._current(), self._peek(1)
        if name.value not in ("untested", "no_example"):
            return
        self._reject_unclosed_block()
        raise ParseError(
            f"'@{name.value}' goes before 'func', not in the function's body"
            + (': @untested("reason")' if name.value == "untested" else ""),
            at.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            self._annotation_before_func_fix(at, name),
        )

    def _annotation_before_func_fix(self, at: Token, name: Token) -> tuple[Fix, ...]:
        """Move the annotation on a line of its own to the line above ``func``."""
        func = self._open_declaration(TokenType.FUNC)
        lines = self._source_lines
        if func is None or lines is None:
            return ()
        if func > 0 and self.tokens[func - 1].type is TokenType.ASYNC:
            func -= 1
        declaration = self.tokens[func]
        before = self.tokens[func - 1] if func > 0 else None
        if before is not None and before.location.line == declaration.location.line:
            if before.type is not TokenType.EXPORT:
                return ()
        elif declaration.location.column != 1:
            return ()  # A method: it needs no example.
        text = lines[at.location.line - 1].strip()
        reason = [token.type for token in self.tokens[self.pos + 2 : self.pos + 5]]
        if name.value == "no_example" or reason[0] is not TokenType.LPAREN:
            length = 2
            if name.value == "untested":
                text = text.replace("@untested", '@untested("no example yet")', 1)
        elif reason == [TokenType.LPAREN, TokenType.STRING, TokenType.RPAREN]:
            length = 5
        else:
            return ()
        following = self._peek(length).location
        if self._line_start(self.pos) is not at or following.line <= at.location.line:
            return ()
        start = declaration.location
        return (
            Fix(
                f"Move '@{name.value}' before 'func'",
                (
                    TextEdit(
                        start.line, start.column, start.line, start.column, f"{text}\n"
                    ),
                    TextEdit(at.location.line, 1, at.location.line + 1, 1, ""),
                ),
            ),
        )

    def _parse_statement(self) -> Statement:
        """Parse a single statement."""
        check_front_end_deadline()
        self._reject_semicolon()
        self._reject_foreign_statement_keyword()
        self._reject_elif()
        if self._current_type is TokenType.AT:
            self._reject_annotation_in_body()
        if self._check(TokenType.ASSERT):
            return self._parse_assert_statement()
        if self._check(TokenType.LET):
            return self._parse_let_statement()
        elif self._check(TokenType.VAR):
            return self._parse_var_statement()
        elif self._check(TokenType.IF, TokenType.WHILE, TokenType.FOR, TokenType.MATCH):
            # Track nesting depth for compound statements to prevent
            # deeply nested code from causing Python RecursionError.
            self._nesting_depth += 1
            if self._nesting_depth > self.MAX_NESTING_DEPTH:
                raise ParseError(
                    f"Statement nesting too deep (>{self.MAX_NESTING_DEPTH})",
                    self._current().location,
                )
            self._open_blocks.append(self.pos)
            try:
                if self._check(TokenType.IF):
                    return self._parse_if_statement()
                elif self._check(TokenType.WHILE):
                    return self._parse_while_statement()
                elif self._check(TokenType.FOR):
                    return self._parse_for_statement()
                else:
                    return self._parse_match_statement()
            finally:
                self._nesting_depth -= 1
                self._open_blocks.pop()
        elif self._check(TokenType.TRY, TokenType.CATCH):
            raise self._error(REMOVED_TRY, ErrorCode.PARSE_REMOVED_SYNTAX)
        elif self._check(TokenType.RETURN):
            return self._parse_return_statement()
        elif self._check(TokenType.BREAK):
            return self._parse_break_statement()
        elif self._check(TokenType.CONTINUE):
            return self._parse_continue_statement()
        elif (
            self._check(TokenType.IDENTIFIER) and self._peek(1).type == TokenType.ASSIGN
        ):
            return self._parse_assign_statement()
        elif self._check(TokenType.IDENTIFIER) and self._peek(1).type in (
            TokenType.LBRACKET,
            TokenType.DOT,
        ):
            return self._parse_compound_assign_or_expr()
        else:
            inner = self._reject_inner_definition()
            return inner if inner is not None else self._parse_expression_statement()

    def _parse_assert_statement(self) -> AssertStatement:
        """Parse: assert expression"""
        location = self._current().location
        keyword = self._expect(TokenType.ASSERT)
        expr = self._parse_expression()
        return AssertStatement(
            location=location,
            expression=expr,
            source_text=self._contract_clause_source(keyword),
        )

    def _parse_let_statement(self) -> Statement:
        """Parse: let x: Type = value, let (x, y) = value, or let Record(a, b) = value"""
        location = self._current().location
        let_token = self._expect(TokenType.LET)
        if self._check(TokenType.LPAREN):
            return self._parse_tuple_destructure(location, mutable=False)
        if (
            self._check(TokenType.TYPE_IDENTIFIER)
            and self._peek(1).type is TokenType.LPAREN
        ):
            return self._parse_pattern_destructure(location, mutable=False)
        self._reject_let_mut(let_token)
        name_token = self._expect(TokenType.IDENTIFIER)
        name = name_token.value
        type_annotation = None
        if self._match(TokenType.COLON):
            type_annotation = self._parse_type()
        self._reject_missing_initializer("let", name, location)
        self._expect(TokenType.ASSIGN)
        value = self._parse_expression()
        statement = LetStatement(
            location=location, name=name, type_annotation=type_annotation, value=value
        )
        statement._name_location = name_token.location
        return statement

    def _parse_var_statement(self) -> Statement:
        """Parse: var x: Type = value, var (x, y) = value, or var Record(a, b) = value"""
        location = self._current().location
        self._expect(TokenType.VAR)
        if self._check(TokenType.LPAREN):
            return self._parse_tuple_destructure(location, mutable=True)
        if (
            self._check(TokenType.TYPE_IDENTIFIER)
            and self._peek(1).type is TokenType.LPAREN
        ):
            return self._parse_pattern_destructure(location, mutable=True)
        name_token = self._expect(TokenType.IDENTIFIER)
        name = name_token.value
        type_annotation = None
        if self._match(TokenType.COLON):
            type_annotation = self._parse_type()
        self._reject_missing_initializer("var", name, location)
        self._expect(TokenType.ASSIGN)
        value = self._parse_expression()
        statement = VarStatement(
            location=location, name=name, type_annotation=type_annotation, value=value
        )
        statement._name_location = name_token.location
        return statement

    def _parse_pattern_destructure(
        self, location: SourceLocation, mutable: bool
    ) -> PatternDestructureStatement:
        """Parse: Constructor(a, b) [: Type] = value"""
        pattern = self._parse_pattern()
        if not isinstance(pattern, ConstructorPattern):
            raise ParseError(
                "Expected a constructor pattern in record destructuring",
                pattern.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        type_annotation: TypeAnnotation = InferredType(location=location)
        if self._match(TokenType.COLON):
            type_annotation = self._parse_type()
        self._expect(TokenType.ASSIGN)
        value = self._parse_expression()
        return PatternDestructureStatement(
            location=location,
            pattern=pattern,
            type_annotation=type_annotation,
            value=value,
            mutable=mutable,
        )

    def _parse_tuple_destructure(
        self, location: SourceLocation, mutable: bool
    ) -> TupleDestructureStatement:
        """Parse: (x, y, ...): (Type, Type, ...) = value"""
        self._expect(TokenType.LPAREN)
        names = [self._expect(TokenType.IDENTIFIER, "Expected variable name")]
        while self._match(TokenType.COMMA):
            names.append(self._expect(TokenType.IDENTIFIER, "Expected variable name"))
        self._expect(TokenType.RPAREN)
        type_annotation: TypeAnnotation = InferredType(location=location)
        if self._match(TokenType.COLON):
            type_annotation = self._parse_type()
        self._expect(TokenType.ASSIGN)
        value = self._parse_expression()
        statement = TupleDestructureStatement(
            location=location,
            names=[name.value for name in names],
            type_annotation=type_annotation,
            value=value,
            mutable=mutable,
        )
        statement._name_locations = tuple(name.location for name in names)
        return statement

    def _parse_assign_statement(self) -> AssignStatement:
        """Parse: x = value"""
        location = self._current().location
        name = self._expect(TokenType.IDENTIFIER).value
        self._expect(TokenType.ASSIGN)
        value = self._parse_expression()
        return AssignStatement(location=location, target=name, value=value)

    def _parse_compound_assign_or_expr(self) -> Statement:
        """Parse an assignment to an index or field (``arr[i] = v``,
        ``obj.f = v``), a compound assignment (``x += v``), or an expression
        statement."""
        location = self._current().location
        start = self.pos
        expr = self._parse_expression()
        self._reject_assignment_to_decrement(expr)
        if self._check(TokenType.COMMA):
            self._reject_tuple_assignment(start, expr)

        operator = self._compound_assign_operator()
        if operator is not None:
            return self._parse_compound_assignment(location, expr, operator)

        assign = self._match(TokenType.ASSIGN)
        if assign is not None:
            value = self._parse_expression()
            _reject_slice_target(expr)
            if isinstance(expr, IndexAccess):
                return IndexAssignStatement(
                    location=location, target=expr.target, index=expr.index, value=value
                )
            elif isinstance(expr, FieldAccess):
                assignment = FieldAssignStatement(
                    location=location,
                    target=expr.target,
                    field_name=expr.field_name,
                    value=value,
                )
                assignment._name_location = expr.name_location
                return assignment
            else:
                # At the `=`: the parser is past the value, often on the
                # next statement.
                raise ParseError(
                    "Invalid assignment target: only variables, fields (x.field), "
                    "and indices (x[i]) can be assigned to",
                    assign.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )

        return ExpressionStatement(location=location, expression=expr)

    def _parse_compound_assignment(
        self, location: SourceLocation, target: Expression, operator: str
    ) -> Statement:
        """Parse the rest of ``target op= value`` as ``target = target op value``.

        The target is read twice, so it may not call a function: a call could
        have an effect, or return a different value the second time.
        """
        operator_location = self._current().location
        self._advance()  # the operator
        self._advance()  # `=`
        _reject_slice_target(target)
        if not isinstance(target, Identifier | IndexAccess | FieldAccess):
            raise ParseError(
                f"Invalid assignment target for '{operator}=': only variables, "
                "fields (x.field), and indices (x[i]) can be assigned to",
                operator_location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        if not _repeatable(target):
            raise ParseError(
                f"The target of '{operator}=' is read and then written, so it "
                "cannot call a function; bind the call's result with 'let' "
                "first, or write the assignment out in full",
                operator_location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        read = copy.deepcopy(target)
        # Lets the checker word an error about reading the target in terms of
        # the compound assignment the program wrote.
        read._compound_operator = operator  # type: ignore[union-attr]
        value = BinaryOp(
            location=target.location,
            operator=operator,
            left=read,
            right=self._parse_expression(),
        )
        if isinstance(target, Identifier):
            return AssignStatement(location=location, target=target.name, value=value)
        if isinstance(target, IndexAccess):
            return IndexAssignStatement(
                location=location, target=target.target, index=target.index, value=value
            )
        assignment = FieldAssignStatement(
            location=location,
            target=target.target,
            field_name=target.field_name,
            value=value,
        )
        assignment._name_location = target.name_location
        return assignment

    def _parse_if_statement(self) -> IfStatement | MatchStatement:
        """Parse: if cond then ... [else ...] end if [label]

        ``if let PATTERN = value then ...`` is the two-arm match
        ``match value with | PATTERN -> ... | _ -> <else branch> end match``,
        which every later pass and backend already handles.
        """
        branches = [self._parse_if_branch()]
        else_body: list[Statement] = []
        while self._check(TokenType.ELSE):
            else_token = self._advance()
            self._reject_trailing_colon("else")
            self._reject_brace_after_else(else_token)
            # A chain may be written as ``else if`` or wrapped with ``if`` at
            # the same indentation.  A more-indented ``if`` remains an
            # ordinary nested statement with its own ``end if``.
            is_else_if = self._check(TokenType.IF) and (
                self._current().location.line == else_token.location.line
                or self._current().location.column <= else_token.location.column
            )
            if not is_else_if:
                else_body = self._parse_statement_list()
                break
            branches.append(self._parse_if_branch())

        self._expect_end(TokenType.IF, self._open_blocks[-1])

        label = None
        if self._check(TokenType.STRING):
            label = self._advance().value

        statement = self._if_statement(branches.pop(), else_body)
        while branches:
            statement = self._if_statement(branches.pop(), [statement])
        statement.label = label
        return statement

    def _parse_if_branch(self) -> _IfBranch:
        """Parse `if cond then ...` or `if let PATTERN = value then ...`."""
        location = self._current().location
        self._expect(TokenType.IF)
        patterns: list[Pattern] | None = None
        if self._match(TokenType.LET):
            patterns = self._parse_arm_patterns()
            if not self._check(TokenType.ASSIGN):
                raise self._error(
                    "Expected '=' after the pattern: if let PATTERN = value then"
                )
            self._advance()
        condition = self._parse_expression()
        if (
            patterns is not None
            and self._check(TokenType.IDENTIFIER)
            and self._current().value == "when"
        ):
            raise self._error(
                "if let takes no guard. Test the condition inside the branch, "
                "or write a match, whose arms take `when`"
            )
        self._expect(TokenType.THEN)
        body = self._parse_statement_list()
        self._reject_brace_around_else()
        return _IfBranch(location, patterns, condition, body, self._current().location)

    def _if_statement(
        self, branch: _IfBranch, else_body: list[Statement]
    ) -> IfStatement | MatchStatement:
        if branch.patterns is None:
            return IfStatement(
                location=branch.location,
                condition=branch.condition,
                then_body=branch.body,
                else_body=else_body,
            )
        # An arm needs a statement; with no else branch it does nothing.
        else_location = branch.else_location
        nothing: list[Statement] = [
            ExpressionStatement(
                location=else_location,
                expression=TupleExpr(location=else_location, elements=[]),
            )
        ]
        arms = self._or_pattern_arms(
            branch.patterns,
            None,
            branch.body or copy.deepcopy(nothing),
            branch.location,
        )
        arms.append(
            MatchArm(
                pattern=WildcardPattern(location=else_location),
                body=else_body or nothing,
                location=else_location,
            )
        )
        let_match = MatchStatement(
            location=branch.location, scrutinee=branch.condition, arms=arms
        )
        let_match._from_if_let = True
        return let_match

    def _parse_while_statement(self) -> WhileStatement:
        """Parse: while cond do ... end while [label]"""
        location = self._current().location
        self._expect(TokenType.WHILE)
        self._reject_while_let()
        condition = self._parse_expression()
        self._expect(TokenType.DO)
        body = self._parse_statement_list()
        self._expect_end(TokenType.WHILE, self._open_blocks[-1])

        label = None
        if self._check(TokenType.STRING):
            label = self._advance().value

        return WhileStatement(
            location=location, condition=condition, body=body, label=label
        )

    def _parse_for_statement(self) -> ForStatement:
        """Parse: for x: Type in items do ... end for [label]

        ``for (a, b) in pairs`` unpacks each element (``_parse_loop_binding``).
        """
        location = self._current().location
        self._expect(TokenType.FOR)
        self._reject_c_style_for()
        variable_location = self._current().location
        variable, var_type, pattern = self._parse_loop_binding()
        self._expect(TokenType.IN)
        self._reject_range_operator()
        iterable = self._parse_expression()
        self._expect(TokenType.DO)
        body = self._parse_statement_list()
        self._expect_end(TokenType.FOR, self._open_blocks[-1])
        if pattern is not None:
            body = self._unpack_loop_body(variable, pattern, body)

        label = None
        if self._check(TokenType.STRING):
            label = self._advance().value

        loop = ForStatement(
            location=location,
            variable=variable,
            var_type=var_type,
            iterable=iterable,
            body=body,
            label=label,
        )
        if pattern is None:
            loop._name_location = variable_location
        return loop

    def _parse_match_statement(self) -> MatchStatement:
        """Parse: match expr with | pattern -> body ... end match [label]"""
        location = self._current().location
        self._expect(TokenType.MATCH)
        scrutinee = self._parse_expression()
        self._expect(TokenType.WITH)

        arms: list[MatchArm] = []
        while self._match(TokenType.BAR):
            arm_location = self._current().location
            patterns = self._parse_arm_patterns()
            guard = None
            if self._check(TokenType.IDENTIFIER) and self._current().value == "when":
                self._advance()  # consume 'when'
                guard = self._parse_expression()
            self._reject_if_guard()
            self._expect(TokenType.ARROW)
            body = self._parse_statement_list()
            if not body:
                raise self._error("Match arm body must contain at least one statement")
            arms.extend(self._or_pattern_arms(patterns, guard, body, arm_location))

        if not arms:
            self._reject_case_arm()
            raise self._error(
                "Match must have at least one arm (each arm starts with '|')"
            )

        next_arm = self._next_arm(arms)
        self._expect_end(TokenType.MATCH, self._open_blocks[-1])

        label = None
        if self._check(TokenType.STRING):
            label = self._advance().value

        statement = MatchStatement(
            location=location, scrutinee=scrutinee, arms=arms, label=label
        )
        statement._next_arm = next_arm
        return statement

    def _parse_return_statement(self) -> ReturnStatement:
        """Parse: return [expr]  (expr is optional, defaults to ())"""
        location = self._current().location
        self._expect(TokenType.RETURN)
        # Spec grammar: return_stmt = "return" expr?
        # Bare `return` is equivalent to `return ()`.  Since Geno does not
        # emit newline tokens, use source locations to keep a statement on the
        # following line from being silently consumed as the return value.
        terminators = (
            TokenType.END,
            TokenType.ELSE,
            TokenType.BAR,
            TokenType.EOF,
        )
        if self._check(*terminators) or self._current().location.line > location.line:
            value: Expression = TupleExpr(location=location, elements=[])
        else:
            value = self._parse_expression()
        return ReturnStatement(location=location, value=value)

    def _parse_break_statement(self) -> BreakStatement:
        """Parse: break"""
        location = self._current().location
        self._expect(TokenType.BREAK)
        return BreakStatement(location=location)

    def _parse_continue_statement(self) -> ContinueStatement:
        """Parse: continue"""
        location = self._current().location
        self._expect(TokenType.CONTINUE)
        return ContinueStatement(location=location)

    def _reject_increment(self) -> None:
        """``i++`` or ``++i`` as a statement (C, JavaScript): Geno writes ``i += 1``."""
        first = self._current()
        postfix = first.type is TokenType.IDENTIFIER
        plus = 1 if postfix else 0
        if not self._at_double(TokenType.PLUS, plus):
            return
        name = first if postfix else self._peek(2)
        last = self._peek(2) if postfix else name
        following = self._peek(3)
        if (
            name.type is not TokenType.IDENTIFIER
            or last.location.line != first.location.line
            or not (
                following.location.line > last.location.line
                or following.type in _STATEMENT_ENDS
            )
        ):
            return
        text = f"{name.value} += 1"
        raise ParseError(
            f"Geno has no '++': write {text}",
            self._peek(plus).location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            self._step_fix(first, last, text),
        )

    def _reject_assignment_to_decrement(self, target: Expression | None) -> None:
        """``i--`` and then ``x = 1`` on the next line, read as ``i - -x = 1``."""
        while isinstance(target, BinaryOp):
            target = target.right
        if (
            isinstance(target, UnaryOp)
            and target._decrement is not None
            and (
                self._check(TokenType.ASSIGN)
                or self._compound_assign_operator() is not None
            )
        ):
            message, location, fixes = target._decrement
            raise ParseError(message, location, ErrorCode.PARSE_INVALID_SYNTAX, fixes)

    def _parse_expression_statement(self) -> Statement:
        """Parse an expression statement, or a compound assignment ``x += v``."""
        self._reject_increment()
        location = self._token_start(self._current())
        start = self._expression_statement = self.pos
        expr = self._parse_expression()
        self._reject_assignment_to_decrement(expr)
        if self._check(TokenType.COMMA, TokenType.ASSIGN):
            self._reject_tuple_assignment(start, expr)
        operator = self._compound_assign_operator()
        if operator is not None:
            return self._parse_compound_assignment(location, expr, operator)
        return ExpressionStatement(location=location, expression=expr)


# Expressions a compound assignment's target may contain: reading them twice
# gives the same value and has no effect.
_REPEATABLE_LEAVES = (
    Identifier,
    IntegerLiteral,
    FloatLiteral,
    StringLiteral,
    BooleanLiteral,
)


def _repeatable(expr: Expression) -> bool:
    """Whether ``expr`` can be evaluated twice with the same result."""
    if isinstance(expr, _REPEATABLE_LEAVES):
        return True
    if isinstance(expr, FieldAccess):
        return _repeatable(expr.target)
    if isinstance(expr, IndexAccess):
        return _repeatable(expr.target) and _repeatable(expr.index)
    if isinstance(expr, BinaryOp):
        return _repeatable(expr.left) and _repeatable(expr.right)
    if isinstance(expr, UnaryOp):
        return _repeatable(expr.operand)
    if isinstance(expr, TupleExpr):
        # A tuple, or a slice's bounds (an empty tuple for one left out).
        return all(_repeatable(element) for element in expr.elements)
    return False


def _reject_slice_target(target: Expression) -> None:
    """Reject an assignment target whose path goes through a slice.

    ``xs[a:b]`` is a new list (proposal 0023), so ``xs[1:] = ys``,
    ``xs[1:][0] = y`` and ``ps[1:][0].x += 1`` would each write to that new
    list and leave ``xs`` and ``ps`` as they were. The error is at the `[`
    of the first slice on the path. A slice in an index
    (``a[len(xs[1:])] = 0``) is a read.
    """
    first: BinaryOp | None = None
    node: Expression = target
    while True:
        if isinstance(node, FieldAccess | IndexAccess):
            node = node.target
        elif isinstance(node, BinaryOp) and node.operator == SLICE_OPERATOR:
            first = node
            node = node.left
        else:
            break
    if first is None:
        return
    if isinstance(target, BinaryOp):  # the target is itself a slice
        advice = (
            "assigning to it would not change what it slices; assign the "
            "whole new value instead, as in xs = xs[:1] + ys"
        )
    else:
        advice = (
            "a write through it would not change what it slices; write "
            "through the list itself, as in xs[1 + i] for xs[1:][i]"
        )
    raise ParseError(
        f"Invalid assignment target: a slice is a new list (or string), so {advice}",
        first.right.location,
        ErrorCode.PARSE_INVALID_SYNTAX,
    )
