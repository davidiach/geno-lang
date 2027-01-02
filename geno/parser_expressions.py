"""
Geno Parser — Expression parsing mixin
========================================

Contains ExpressionParserMixin with all expression parsing methods.
"""

from __future__ import annotations

from itertools import takewhile
from typing import NamedTuple, NoReturn, Union

from .ast_nodes import (
    FORMAT_OPERATOR,
    SLICE_OPERATOR,
    AwaitExpr,
    BinaryOp,
    BooleanLiteral,
    CallArg,
    ConstructorCall,
    Expression,
    FieldAccess,
    FloatLiteral,
    FStringExpr,
    FunctionCall,
    Identifier,
    IndexAccess,
    IntegerLiteral,
    LambdaExpr,
    ListComprehension,
    ListLiteral,
    LiteralPattern,
    MapEntry,
    MapLiteral,
    MatchArm,
    MatchExpr,
    Pattern,
    Pipeline,
    PipelineStage,
    PlaceholderExpr,
    PropagateExpr,
    ReturnStatement,
    Statement,
    StringLiteral,
    TupleExpr,
    TypeAnnotation,
    TypedHole,
    TypeIdentifier,
    UnaryOp,
    WildcardPattern,
    WithExpr,
)
from .diagnostics import ErrorCode, Fix, TextEdit, insert_fix, replace_fix
from .execution_limits import check_front_end_deadline
from .lexer import Lexer, LexerError, string_literal_end
from .parser_base import _STATEMENT_ENDS, REMOVED_THROW, ParseError
from .parser_foreign import ForeignSyntaxMixin
from .parser_patterns import first_await
from .tokens import SourceLocation, Token, TokenType, token_type_to_str

# Tokens an expression can start with.
_OPERAND_STARTS = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.TYPE_IDENTIFIER,
        TokenType.INTEGER,
        TokenType.FLOAT,
        TokenType.STRING,
        TokenType.FSTRING,
        TokenType.TRUE,
        TokenType.FALSE,
        TokenType.LPAREN,
        TokenType.LBRACKET,
        TokenType.LBRACE,
        TokenType.MINUS,
        TokenType.TILDE,
        TokenType.IF,
        TokenType.MATCH,
        TokenType.FN,
        TokenType.AWAIT,
    }
)

# The keywords that no value starts with and that a name could well be.
_NAME_LIKE_KEYWORDS = frozenset(
    {
        TokenType.TYPE,
        TokenType.TEST,
        TokenType.EXAMPLE,
        TokenType.REF,
        TokenType.END,
        TokenType.WHERE,
        TokenType.IMPORT,
        TokenType.EXPORT,
        TokenType.TRAIT,
        TokenType.IMPL,
    }
)

# What `*` repeats in Python.
_REPEATED = (ListLiteral, StringLiteral)

_OPENING_BRACKETS = frozenset({TokenType.LPAREN, TokenType.LBRACKET, TokenType.LBRACE})
_CLOSING_BRACKETS = frozenset({TokenType.RPAREN, TokenType.RBRACKET, TokenType.RBRACE})
# The keyword a block's condition or value follows, and what ends one.
_HEADER_KEYWORDS = frozenset(
    {TokenType.IF, TokenType.WHILE, TokenType.FOR, TokenType.MATCH}
)
_BLOCK_OPENERS = frozenset(
    {TokenType.THEN, TokenType.DO, TokenType.WITH, TokenType.LBRACE}
)
_HEADER_ENDS = _BLOCK_OPENERS | {
    TokenType.ELSE,
    TokenType.ARROW,
    TokenType.RETURN,
    TokenType.END,
}

# An `if` expression with more `else if` conditions than this, in a row, is one
# match that tests them in turn. A match in the else branch of each, as for
# fewer, costs every later pass call depth.
_MAX_NESTED_CONDITIONS = 24


class _IfValueBranch(NamedTuple):
    """One `if c then a else` of an `if` expression."""

    location: SourceLocation
    patterns: list[Pattern] | None  # of an `if let`
    condition: Expression  # or the value an `if let` matches
    value: Expression


def _if_arm(
    pattern: Pattern, value: Expression, guard: Expression | None = None
) -> MatchArm:
    body: list[Statement] = [ReturnStatement(location=value.location, value=value)]
    return MatchArm(pattern=pattern, body=body, location=value.location, guard=guard)


def _format_spec_start(expr_text: str) -> int | None:
    """Where an interpolation's format spec starts, or None without one.

    The spec follows the first ``:`` that is outside every bracket and string
    literal: a named argument or a slice is inside brackets, so its colon is
    not that one. Everything after it is the spec, a ``:`` fill included.
    """
    depth = 0
    index = 0
    while index < len(expr_text):
        char = expr_text[index]
        if char == '"':
            index = string_literal_end(expr_text, index)
            continue
        if expr_text.startswith("/*", index):
            end = expr_text.find("*/", index + 2)
            if end == -1:
                return None  # Let the lexer diagnose the unterminated comment.
            index = end + 2
            continue
        if expr_text.startswith("//", index):
            end = expr_text.find("\n", index + 2)
            if end == -1:
                return None
            index = end + 1
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == ":" and depth == 0:
            return index
        index += 1
    return None


class ExpressionParserMixin(ForeignSyntaxMixin):
    """Mixin providing expression parsing methods for the Parser."""

    def _parse_expression(self) -> Expression:
        """Parse an expression."""
        check_front_end_deadline()
        self._nesting_depth += 1
        if self._nesting_depth > self.MAX_NESTING_DEPTH:
            raise ParseError(
                f"Expression nesting too deep (>{self.MAX_NESTING_DEPTH})",
                self._current().location,
            )
        start = self.pos
        try:
            value = self._parse_pipeline()
            if self._current_type is TokenType.IF:
                self._reject_conditional_expression(start)
            return value
        finally:
            self._nesting_depth -= 1

    def _parse_pipeline(self) -> Expression:
        """Parse pipeline expression: expr |> f |> g"""
        left = self._parse_logical_expr(1)

        if self._current_type is TokenType.PIPE:
            stages: list[PipelineStage] = []
            while self._current_type is TokenType.PIPE:
                self._advance()
                stages.append(self._parse_pipeline_stage())
                if self._current_type in self._PIPELINE_POSTFIX:
                    # `xs |> map(_, f)[0]` indexes the stage's result rather
                    # than leaving `[0]` behind as a statement of its own
                    # (#138); later stages continue from the indexed value.
                    left = self._parse_pipeline_postfix(
                        Pipeline(location=left.location, initial=left, stages=stages)
                    )
                    stages = []
            if not stages:
                return left
            return Pipeline(location=left.location, initial=left, stages=stages)

        return left

    _PIPELINE_POSTFIX = frozenset(
        {TokenType.LBRACKET, TokenType.DOT, TokenType.QUESTION}
    )

    def _parse_pipeline_postfix(self, expr: Expression) -> Expression:
        """Apply the postfixes (index, field, `?`, call) that follow a stage."""
        return self._parse_postfix_chain(expr)

    def _parse_pipeline_stage(self) -> PipelineStage:
        """Parse a single pipeline stage: f or f(args)"""
        location = self._current().location
        func = self._parse_pipeline_stage_function()
        args: list[CallArg] = []
        if self._current_type is TokenType.LPAREN:
            args = self._parse_call_arguments(placeholders=True)
        named = any(arg.name is not None for arg in args)
        stage = PipelineStage(
            function=func,
            arguments=[arg.value for arg in args],
            location=location,
            argument_names=[arg.name for arg in args] if named else None,
        )
        stage._argument_name_locations = tuple(arg._name_location for arg in args)
        return stage

    def _parse_pipeline_stage_function(self) -> Expression:
        """Parse a pipeline stage callable, allowing qualified names."""
        func = self._parse_primary()
        while self._current_type is TokenType.DOT:
            self._advance()
            name = self._expect(TokenType.IDENTIFIER)
            func = FieldAccess(
                location=func.location,
                target=func,
                field_name=name.value,
                name_location=name.location,
            )
        return func

    def _parse_logical_expr(self, min_precedence: int) -> Expression:
        """Parse logical `or` / `and` expressions using precedence climbing."""
        left = self._parse_not_expr()
        precedence_map = self._LOGICAL_PRECEDENCE
        operator_text = self._LOGICAL_OPERATOR_TEXT

        while True:
            current_type = self._current_type
            precedence = precedence_map.get(current_type)
            if precedence is None or precedence < min_precedence:
                return left

            location = left.location
            self._advance()
            right = self._parse_logical_expr(precedence + 1)
            left = BinaryOp(
                location=location,
                operator=operator_text[current_type],
                left=left,
                right=right,
            )

    def _parse_not_expr(self) -> Expression:
        """Parse: not expr"""
        if self._current_type is TokenType.NOT:
            self._advance()
            self._nesting_depth += 1
            if self._nesting_depth > self.MAX_NESTING_DEPTH:
                raise ParseError(
                    f"Expression nesting too deep (>{self.MAX_NESTING_DEPTH})",
                    self._current().location,
                )
            try:
                location = self._current().location
                operand = self._parse_not_expr()
                return UnaryOp(location=location, operator="not", operand=operand)
            finally:
                self._nesting_depth -= 1
        return self._parse_infix_expr(1)

    def _parse_infix_expr(self, min_precedence: int) -> Expression:
        """Parse infix operators using precedence climbing."""
        start = self.pos
        left = self._parse_unary()
        precedence_map = self._INFIX_PRECEDENCE
        operator_text = self._INFIX_OPERATOR_TEXT
        comparison_tokens = self._COMPARISON_TOKENS
        right_associative_tokens = self._RIGHT_ASSOCIATIVE_TOKENS

        while True:
            current_type = self._current_type
            precedence = precedence_map.get(current_type)
            if (
                precedence is None
                and current_type is TokenType.NOT
                and min_precedence <= precedence_map[TokenType.IN]
                and self._peek(1).type is TokenType.IN
            ):
                # `x not in c` is `not (x in c)`.
                location = left.location
                self._advance()
                self._advance()
                right = self._parse_nested_infix_expr(precedence_map[TokenType.IN] + 1)
                if self._current_type in comparison_tokens:
                    raise self._error(
                        "Comparison chaining is not supported; "
                        "write 'a < b and b < c' instead"
                    )
                return UnaryOp(
                    location=location,
                    operator="not",
                    operand=BinaryOp(
                        location=location, operator="in", left=left, right=right
                    ),
                )
            if precedence is None or precedence < min_precedence:
                if (
                    current_type is TokenType.IDENTIFIER
                    and self._current_token.value == "is"
                ):
                    self._reject_is(left, start)
                return left
            if (
                current_type in self._COMPOUND_ASSIGN_OPERATORS
                and self._compound_assign_operator() is not None
            ):
                # `x += v` ends the expression `x`; the statement is the
                # compound assignment.
                return left

            location = left.location
            operator_token = self._advance()
            operator = operator_text[current_type]
            if current_type is TokenType.LT:
                self._reject_diamond_operator(operator_token)

            if current_type in comparison_tokens:
                right = self._parse_nested_infix_expr(precedence + 1)
                if self._current_type in comparison_tokens:
                    raise self._error(
                        "Comparison chaining is not supported; "
                        "write 'a < b and b < c' instead"
                    )
                return BinaryOp(
                    location=location, operator=operator, left=left, right=right
                )

            next_precedence = (
                precedence
                if current_type in right_associative_tokens
                else precedence + 1
            )
            operator_index = self.pos - 1
            right = self._parse_nested_infix_expr(next_precedence)
            product = BinaryOp(
                location=location, operator=operator, left=left, right=right
            )
            if current_type is TokenType.STAR and (
                isinstance(left, _REPEATED) or isinstance(right, _REPEATED)
            ):
                product._repetition_fix = self._repetition_fix(
                    left, right, start, operator_index
                )
            left = product

    def _parse_nested_infix_expr(self, min_precedence: int) -> Expression:
        """Parse a recursive infix operand while enforcing expression depth."""
        self._nesting_depth += 1
        if self._nesting_depth > self.MAX_NESTING_DEPTH:
            raise ParseError(
                f"Expression nesting too deep (>{self.MAX_NESTING_DEPTH})",
                self._current().location,
            )
        try:
            return self._parse_infix_expr(min_precedence)
        finally:
            self._nesting_depth -= 1

    def _parse_unary(self) -> Expression:
        """Parse: -expr or ~expr"""
        if self._current_type is TokenType.TILDE:
            self._advance()
            self._nesting_depth += 1
            if self._nesting_depth > self.MAX_NESTING_DEPTH:
                raise ParseError(
                    f"Expression nesting too deep (>{self.MAX_NESTING_DEPTH})",
                    self._current().location,
                )
            try:
                location = self._current().location
                operand = self._parse_unary()
                return UnaryOp(location=location, operator="~", operand=operand)
            finally:
                self._nesting_depth -= 1
        if self._current_type is TokenType.MINUS:
            decrement = self._decrement_error()
            self._advance()
            self._nesting_depth += 1
            if self._nesting_depth > self.MAX_NESTING_DEPTH:
                raise ParseError(
                    f"Expression nesting too deep (>{self.MAX_NESTING_DEPTH})",
                    self._current().location,
                )
            try:
                location = self._current().location
                operand = self._parse_unary()
            except ParseError as error:
                if decrement is None:
                    raise
                message, location, fixes = decrement
                raise ParseError(
                    message, location, ErrorCode.PARSE_INVALID_SYNTAX, fixes
                ) from error
            finally:
                self._nesting_depth -= 1
            negated = UnaryOp(location=location, operator="-", operand=operand)
            negated._decrement = decrement
            return negated
        return self._parse_call()

    def _decrement_error(
        self,
    ) -> tuple[str, SourceLocation, tuple[Fix, ...]] | None:
        """What to report for an ``i--`` (C, JavaScript) that ends at this ``-``.

        Geno reads it as ``i - -x`` with the ``x`` of the next line, which is
        valid when that is a number. So this is not an error by itself, but
        the one to report in place of any that this reading causes.
        """
        target, following = self._peek(-2), self._peek(1)
        minus = self._peek(-1).location
        if not (
            self.pos >= 2
            and self._at_double(TokenType.MINUS, -1)
            and target.type in (TokenType.IDENTIFIER, TokenType.RBRACKET)
            and target.location.line == minus.line
            and (
                following.location.line > minus.line
                or following.type not in _OPERAND_STARTS
            )
        ):
            return None
        if self.pos - 2 == self._expression_statement and (
            following.location.line > minus.line or following.type in _STATEMENT_ENDS
        ):
            # What follows was meant as a statement too, maybe another `j--`.
            self._expression_statement = self.pos + 1
            text = f"{target.value} -= 1"
            fixes = self._step_fix(target, self._current(), text)
            return f"Geno has no '--': write {text}", minus, fixes
        return (
            "Geno has no '--': subtract 1 in a statement of its own, i -= 1",
            minus,
            (),
        )

    def _parse_call(self) -> Expression:
        """Parse function calls and index access: f(x), arr[i]"""
        start = self.pos
        expr = self._parse_primary()
        current_type = self._current_type
        tokens = self.tokens
        tokens_len = self._tokens_len

        if (
            current_type is not TokenType.LPAREN
            and current_type is not TokenType.LBRACKET
            and current_type is not TokenType.DOT
            and current_type is not TokenType.QUESTION
        ):
            if current_type is not TokenType.WITH:
                return expr
            next_pos = self.pos + 1
            if next_pos >= tokens_len or tokens[next_pos].type is not TokenType.LPAREN:
                self._reject_bare_update(start)
                return expr
            return self._parse_with_expr(expr)

        expr = self._parse_postfix_chain(expr, start)
        current_type = self._current_type

        # Check for `with` expression: expr with (field: val, ...)
        # Only parse if `with` is followed by `(` to avoid conflict with `match ... with`
        if current_type is TokenType.WITH:
            next_pos = self.pos + 1
            if next_pos < tokens_len and tokens[next_pos].type is TokenType.LPAREN:
                return self._parse_with_expr(expr)
            self._reject_bare_update(start)

        return expr

    def _parse_postfix_chain(
        self, expr: Expression, start: int | None = None
    ) -> Expression:
        """Apply call, index, field and `?` postfixes to ``expr``.

        ``start`` is the position of its first token.
        """
        while True:
            current_type = self._current_type
            if current_type is TokenType.LPAREN:
                callee = expr
                expr = self._parse_function_call(callee)
                if start is not None:
                    expr._start = self.tokens[start].location
                    expr._close = self.tokens[self.pos - 1].location
                    if type(callee) is FieldAccess and callee.field_name == "join":
                        expr._rewrite_fix = self._joined_text_fix(callee, expr, start)
            elif current_type is TokenType.LBRACKET:
                bracket = self._advance()
                if (
                    type(expr) is Identifier
                    and expr.name == "json_decode"
                    and self._check(TokenType.TYPE_IDENTIFIER, TokenType.LPAREN)
                ):
                    typed_call = self._try_parse_typed_json_call(expr)
                    if typed_call is not None:
                        expr = typed_call
                        continue
                if self._current_type is TokenType.COLON:
                    expr = self._parse_slice(expr, None, bracket.location)
                    continue
                # Index access
                index = self._parse_expression()
                if self._current_type is TokenType.COLON:
                    expr = self._parse_slice(expr, index, bracket.location)
                    continue
                self._expect(TokenType.RBRACKET)
                expr = IndexAccess(location=expr.location, target=expr, index=index)
            elif current_type is TokenType.DOT:
                self._advance()
                if self._check(TokenType.DOT):
                    raise ParseError(
                        "Geno has no range operator: write range(start, stop), "
                        "which counts from start up to stop - 1",
                        self.tokens[self.pos - 1].location,
                        ErrorCode.PARSE_INVALID_SYNTAX,
                    )
                if self._check(TokenType.INTEGER):
                    # Tuple field: pair.0 is the index access pair[0].
                    index_token = self._advance()
                    expr = IndexAccess(
                        location=expr.location,
                        target=expr,
                        index=IntegerLiteral(
                            location=index_token.location, value=index_token.value
                        ),
                    )
                    continue
                if self._check(TokenType.FLOAT):
                    raise self._error(
                        "Write a nested tuple field with parentheses, as in (t.0).1"
                    )
                # Field access
                if self._current_type is TokenType.TYPE_IDENTIFIER:
                    self._reject_qualified_name()
                name = self._expect(TokenType.IDENTIFIER)
                expr = FieldAccess(
                    location=expr.location,
                    target=expr,
                    field_name=name.value,
                    name_location=name.location,
                )
            elif current_type is TokenType.QUESTION:
                self._reject_coalesce(start)
                self._reject_ternary(self._advance())
                # Propagation operator: expr?
                expr = PropagateExpr(location=expr.location, operand=expr)
            else:
                break
        return expr

    def _shorthand_value(self, name: Token) -> Identifier:
        """The value of the shorthand ``name:``, whose ``:`` was just read."""
        value = Identifier(location=name.location, name=name.value)
        value._shorthand_end = self._token_end(self.tokens[self.pos - 1])
        return value

    def _parse_function_call(
        self, callee: Expression, type_argument: TypeAnnotation | None = None
    ) -> FunctionCall:
        args = self._parse_call_arguments()
        call = FunctionCall(location=callee.location, function=callee, arguments=args)
        call._type_argument = type_argument
        return call

    def _parse_call_arguments(self, *, placeholders: bool = False) -> list[CallArg]:
        """Parse `(a, name: b)`; a pipeline stage's may be the `_` placeholder."""
        self._advance()  # consume '('
        args: list[CallArg] = []
        if self._current_type is not TokenType.RPAREN:
            while True:
                if (
                    self._current_type is TokenType.IDENTIFIER
                    and self._peek(1).type is TokenType.COLON
                ):
                    name_tok = self._advance()
                    name = name_tok.value
                    self._expect(TokenType.COLON)
                    if self._current_type in (TokenType.COMMA, TokenType.RPAREN):
                        value: Expression = self._shorthand_value(name_tok)
                    else:
                        if self._current_type is TokenType.BAR:
                            self._reject_closure_bars()
                        value_start = self.pos
                        if placeholders and self._current_type is TokenType.UNDERSCORE:
                            value = PlaceholderExpr(location=self._advance().location)
                        else:
                            value = self._parse_expression()
                        if self._current_type is TokenType.ARROW:
                            self._reject_arrow_lambda(value_start)
                    arg = CallArg(value=value, name=name)
                    arg._name_location = name_tok.location
                    args.append(arg)
                else:
                    if self._current_type is TokenType.BAR:
                        self._reject_closure_bars()
                    argument_start = self.pos
                    first_token = self._current_token
                    if placeholders and self._current_type is TokenType.UNDERSCORE:
                        value = PlaceholderExpr(location=self._advance().location)
                    else:
                        value = self._parse_expression()
                    argument = CallArg(value=value)
                    argument._start = self._token_start(first_token)
                    args.append(argument)
                    if self._current_type is TokenType.ARROW:
                        self._reject_arrow_lambda(argument_start)
                if self._current_type is not TokenType.COMMA:
                    break
                self._advance()
                if self._current_type is TokenType.RPAREN:
                    break
        if self._current_type is TokenType.FOR and len(args) == 1:
            self._reject_generator(args[0])
        if self._current_type is TokenType.ASSIGN:
            self._reject_assigned_name("f({}: 1)")
        self._expect(TokenType.RPAREN)
        return args

    def _try_parse_typed_json_call(self, expr: Identifier) -> FunctionCall | None:
        """Read brackets as a type only when they are followed by a call."""
        start = self.pos
        try:
            annotation = self._parse_type()
            self._expect(TokenType.RBRACKET)
        except ParseError:
            self._restore_postfix_position(start)
            return None
        if self._current_type is not TokenType.LPAREN:
            self._restore_postfix_position(start)
            return None

        # A constructor or tuple of constructors can also be a map key.
        # Preserve the index for the checker if the name is shadowed.
        after_brackets = self.pos
        self._restore_postfix_position(start)
        callee: Expression = expr
        try:
            index = self._parse_expression()
            if self.pos == after_brackets - 1:
                callee = IndexAccess(location=expr.location, target=expr, index=index)
        except ParseError:
            pass  # Only the type reading is valid.
        finally:
            self._restore_postfix_position(after_brackets)
        return self._parse_function_call(callee, annotation)

    def _restore_postfix_position(self, pos: int) -> None:
        self.pos = pos
        self._current_token = self.tokens[pos]
        self._current_type = self._current_token.type

    def _parse_slice(
        self,
        target: Expression,
        start: Expression | None,
        bracket: SourceLocation,
    ) -> BinaryOp:
        """Parse the rest of ``target[start:stop]`` from its ``:``.

        Either bound may be left out. The slice is a binary operation on the
        target and the pair of bounds, so every pass that walks operands
        reaches all three.
        """
        self._expect(TokenType.COLON)
        stop: Expression | None = None
        if self._current_type not in (TokenType.RBRACKET, TokenType.COLON):
            stop = self._parse_expression()
        if self._current_type is TokenType.COLON:
            raise self._error(
                "A slice takes no step: write xs[start:stop]. Use reverse(xs) "
                "to reverse, or a comprehension to take every nth element"
            )
        self._expect(TokenType.RBRACKET)
        for written in (start, stop):
            # A left-out bound is the empty tuple (see slice_bounds), so a
            # written `()` would silently read as one.
            if isinstance(written, TupleExpr) and not written.elements:
                raise ParseError(
                    "A slice bound is an Int; to slice from the start or to the "
                    "end, leave the bound out, as in xs[:2] or xs[1:]",
                    written.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )

        def bound(value: Expression | None) -> Expression:
            return (
                value if value is not None else TupleExpr(location=bracket, elements=[])
            )

        return BinaryOp(
            location=target.location,
            operator=SLICE_OPERATOR,
            left=target,
            right=TupleExpr(location=bracket, elements=[bound(start), bound(stop)]),
        )

    def _parse_with_expr(self, target: Expression) -> WithExpr:
        """Parse: expr with (field1: val1, field2:, ...)"""
        self._expect(TokenType.WITH)
        self._expect(TokenType.LPAREN)
        updates: list[tuple[str, Expression]] = []
        name_locations: list[SourceLocation] = []
        if not self._check(TokenType.RPAREN):
            while True:
                field_tok = self._expect(TokenType.IDENTIFIER)
                self._reject_assigned_name("value with ({}: 1)")
                self._expect(TokenType.COLON)
                if self._current_type in (TokenType.COMMA, TokenType.RPAREN):
                    value: Expression = self._shorthand_value(field_tok)
                else:
                    value = self._parse_expression()
                updates.append((field_tok.value, value))
                name_locations.append(field_tok.location)
                if not self._match(TokenType.COMMA):
                    break
                if self._check(TokenType.RPAREN):
                    break
        self._expect(TokenType.RPAREN)
        update = WithExpr(location=target.location, target=target, updates=updates)
        update._field_name_locations = tuple(name_locations)
        return update

    def _parse_fstring(self) -> FStringExpr:
        """Parse an f-string token into an FStringExpr node."""
        token = self._advance()
        location = token.location
        raw, interp_locations, interp_spans = token.value

        parts: list[Union[str, Expression]] = []
        text_start = 0
        for (expr_start, expr_end), expr_location in zip(
            interp_spans, interp_locations
        ):
            # The text before the interpolation, without its opening `{`.
            if expr_start - 1 > text_start:
                parts.append(raw[text_start : expr_start - 1])
            expr_text = raw[expr_start:expr_end]
            spec_at = _format_spec_start(expr_text)
            spec_text = None
            if spec_at is not None:
                expr_text, spec_text = expr_text[:spec_at], expr_text[spec_at + 1 :]
            if not expr_text.strip():
                raise ParseError("Empty expression in f-string", expr_location)
            value = self._parse_fstring_expr(expr_text, expr_location)
            if spec_text is not None:
                value = BinaryOp(
                    location=value.location,
                    operator=FORMAT_OPERATOR,
                    left=value,
                    right=StringLiteral(location=expr_location, value=spec_text),
                )
            parts.append(value)
            text_start = expr_end + 1  # past the closing `}`
        if text_start < len(raw):
            parts.append(raw[text_start:])

        if not parts:
            parts.append("")

        return FStringExpr(location=location, parts=parts)

    def _parse_fstring_expr(
        self, expr_text: str, base_location: SourceLocation
    ) -> Expression:
        """Tokenize and parse a single expression from an f-string.

        The expression is read from where it is written in the source, so its
        nodes and errors carry their true locations.
        """
        lexer = Lexer(expr_text, base_location.filename)
        lexer.line = base_location.line
        lexer.column = base_location.column
        try:
            tokens = lexer.tokenize()
        except LexerError as e:
            raise ParseError(
                f"Invalid expression in f-string: {e.message}",
                e.location,
                fixes=e.fixes,
            ) from e
        # Import here to avoid circular import; at runtime the final Parser class exists.
        from .parser import Parser

        sub_parser = Parser(tokens)
        # Interpolations share the enclosing program's synthetic namespace.
        sub_parser._synthetic_names = self._synthetic_names
        sub_parser._loop_binding_reserved = self._loop_binding_reserved
        # Nesting counts across f-string levels, so deeply nested f-strings
        # meet the same limit as any other deeply nested expression.
        sub_parser._nesting_depth = self._nesting_depth
        sub_parser._in_test_block = self._in_test_block
        try:
            expr = sub_parser._parse_expression()
        except ParseError as e:
            raise ParseError(e.message, e.location, e.error_code, e.fixes) from e
        finally:
            for error in sub_parser.errors:
                self._record_error(error)
        if not sub_parser._check(TokenType.EOF):
            current = sub_parser._current()
            raise ParseError(
                f"Unexpected token in f-string expression: {current}",
                current.location,
            )
        return expr

    def _reject_bare_lambda_parameters(self) -> None:
        """``fn x -> body``: the parameters of a Geno lambda are in parentheses."""
        current = self._current()
        if current.type is not TokenType.IDENTIFIER:
            return
        names = [current]
        offset = 1
        while self._peek(offset).type is TokenType.COMMA:
            name = self._peek(offset + 1)
            if name.type is not TokenType.IDENTIFIER:
                return
            names.append(name)
            offset += 2
        if self._peek(offset).type is not TokenType.ARROW:
            return
        start = current.location
        end = self._token_end(names[-1])
        fn_token = self.tokens[self.pos - 1]
        after_fn = SourceLocation(
            fn_token.location.line, fn_token.location.column + 2, start.filename
        )
        opening = (
            TextEdit(after_fn.line, after_fn.column, start.line, start.column, "(")
            if after_fn.line == start.line
            else TextEdit(start.line, start.column, start.line, start.column, "(")
        )
        raise ParseError(
            "Write a lambda's parameters in parentheses, as in fn(x) -> body",
            start,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (
                Fix(
                    "Add parentheses",
                    (
                        opening,
                        TextEdit(end.line, end.column, end.line, end.column, ")"),
                    ),
                ),
            ),
        )

    def _reject_arrow_lambda(self, argument_start: int) -> None:
        """``xs.map(x -> x * 2)`` (Java, Kotlin) or ``(a, b) -> a + b``.

        Called when ``->`` follows a call argument, where it can only mean a
        lambda written without ``fn``.
        """
        first = self.tokens[argument_start]
        last = self.tokens[self.pos - 1]
        arrow = self._current().location
        fixes: tuple[Fix, ...] = ()
        if argument_start == self.pos - 1 and first.type is TokenType.IDENTIFIER:
            fixes = (
                insert_fix(
                    "Write fn(...)",
                    [(first.location, "fn("), (self._token_end(first), ")")],
                ),
            )
        elif (
            first.type is TokenType.LPAREN
            and last.type is TokenType.RPAREN
            and all(
                token.type in (TokenType.IDENTIFIER, TokenType.COMMA)
                for token in self.tokens[argument_start + 1 : self.pos - 1]
            )
        ):
            fixes = (insert_fix("Write fn(...)", [(first.location, "fn")]),)
        raise ParseError(
            "Geno writes a lambda as fn(x) -> body",
            arrow,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _reject_closure_bars(self) -> None:
        """``|a, b| a + b`` (Rust, Ruby): Geno writes ``fn(a, b) -> a + b``."""
        start = self._current().location
        names: list[str] = []
        offset = 1
        while self._peek(offset).type is TokenType.IDENTIFIER:
            names.append(self._peek(offset).value)
            offset += 1
            if self._peek(offset).type is TokenType.COMMA:
                offset += 1
        closing = self._peek(offset)
        fixes: tuple[Fix, ...] = ()
        if closing.type is TokenType.BAR and closing.location.line == start.line:
            text = f"fn({', '.join(names)}) ->"
            fixes = (
                Fix(
                    f"Write '{text}'",
                    (
                        TextEdit(
                            start.line,
                            start.column,
                            closing.location.line,
                            closing.location.column + 1,
                            text,
                        ),
                    ),
                ),
            )
        raise ParseError(
            "Geno writes a lambda as fn(x) -> body, not |x| body",
            start,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _reject_python_lambda(self) -> None:
        """``lambda x, y: body`` is Python; Geno writes ``fn(x, y) -> body``.

        Only with a parameter: ``lambda:`` alone could be a map key named
        ``lambda``, but a name followed by a name is never Geno.
        """
        start = self._current().location
        names: list[str] = []
        offset = 1
        while True:
            token = self._peek(offset)
            if token.location.line != start.line:
                return
            if token.type is TokenType.COLON:
                if not names:
                    return
                break
            if token.type is not TokenType.IDENTIFIER:
                return
            names.append(token.value)
            offset += 1
            if self._peek(offset).type is TokenType.COMMA:
                offset += 1
        colon = self._peek(offset).location
        raise ParseError(
            "Geno writes a lambda as 'fn(x) -> body', not 'lambda x: body'",
            start,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (
                Fix(
                    f"Write 'fn({', '.join(names)}) ->'",
                    (
                        TextEdit(
                            start.line,
                            start.column,
                            colon.line,
                            colon.column + 1,
                            f"fn({', '.join(names)}) ->",
                        ),
                    ),
                ),
            ),
        )

    def _parse_primary(self) -> Expression:
        """Parse primary expression (literals, identifiers, grouping)."""
        current = self._current()
        current_type = current.type
        location = current.location

        if current_type is TokenType.IDENTIFIER:
            if current.value == "lambda":
                self._reject_python_lambda()
            if current.value == "new":
                self._reject_new_keyword(current)
            return Identifier(location=location, name=self._advance().value)

        if current_type is TokenType.TYPE_IDENTIFIER:
            name_token = self._advance()
            name = name_token.value
            if (
                self._current_type is TokenType.LBRACE
                and self._current().location.line == location.line
                and not self._brace_opens_block()
            ):
                self._reject_struct_literal(name_token)
            if self._current_type is TokenType.LPAREN:
                self._advance()
                args: list[Expression] = []
                arg_names: list[str | None] = []
                name_locations: list[SourceLocation | None] = []
                if self._current_type is not TokenType.RPAREN:
                    while True:
                        if (
                            self._current_type is TokenType.IDENTIFIER
                            and self._peek(1).type is TokenType.COLON
                        ):
                            name_tok = self._advance()
                            arg_names.append(name_tok.value)
                            name_locations.append(name_tok.location)
                            self._expect(TokenType.COLON)
                            if self._current_type in (
                                TokenType.COMMA,
                                TokenType.RPAREN,
                            ):
                                args.append(self._shorthand_value(name_tok))
                            else:
                                args.append(self._parse_expression())
                        else:
                            arg_names.append(None)
                            name_locations.append(None)
                            args.append(self._parse_expression())
                        if self._current_type is not TokenType.COMMA:
                            break
                        self._advance()
                        if self._current_type is TokenType.RPAREN:
                            break
                if self._current_type is TokenType.ASSIGN:
                    self._reject_assigned_name(name + "({}: 1)")
                self._expect(TokenType.RPAREN)
                construction = ConstructorCall(
                    location=location, constructor=name, arguments=args
                )
                if any(n is not None for n in arg_names):
                    construction.argument_names = arg_names
                    construction._argument_name_locations = tuple(name_locations)
                return construction
            # Known zero-argument constructors are constructor calls without parens
            if name in ("None",):
                return ConstructorCall(
                    location=location, constructor=name, arguments=[]
                )
            return TypeIdentifier(location=location, name=name)

        # Literals
        if current_type is TokenType.INTEGER:
            return IntegerLiteral(location=location, value=self._advance().value)
        if current_type is TokenType.FLOAT:
            return FloatLiteral(location=location, value=self._advance().value)
        if current_type is TokenType.STRING:
            return StringLiteral(location=location, value=self._advance().value)
        if current_type is TokenType.FSTRING:
            return self._parse_fstring()
        if current_type is TokenType.TRUE:
            self._advance()
            return BooleanLiteral(location=location, value=True)
        if current_type is TokenType.FALSE:
            self._advance()
            return BooleanLiteral(location=location, value=False)

        if current_type is TokenType.THROW:
            raise self._error(REMOVED_THROW, ErrorCode.PARSE_REMOVED_SYNTAX)

        # await expression
        if current_type is TokenType.AWAIT:
            self._advance()
            operand_start = self._current().location
            await_expr = AwaitExpr(location=location, expr=self._parse_expression())
            await_expr._operand_start = operand_start
            return await_expr

        # List literal or list comprehension
        if current_type is TokenType.LBRACE:
            return self._parse_map_literal()

        if current_type is TokenType.LBRACKET:
            self._advance()
            if self._current_type is TokenType.RBRACKET:
                self._advance()
                return ListLiteral(location=location, elements=[])

            first_expr = self._parse_expression()

            # Check for list comprehension: [expr for var: Type in iterable]
            if self._current_type is TokenType.FOR:
                self._advance()  # consume 'for'
                variable_location = self._current().location
                variable, var_type, pattern = self._parse_loop_binding()
                self._expect(TokenType.IN)
                iterable = self._parse_expression()
                condition = None
                if self._current_type is TokenType.IF:
                    self._advance()
                    condition = self._parse_expression()
                self._expect(TokenType.RBRACKET)
                if pattern is not None:
                    awaited = first_await([first_expr, condition])
                    if awaited is not None:
                        # The unpacking lowers to a match expression, which the
                        # compiled backends evaluate in a function of its own.
                        raise ParseError(
                            "A comprehension that unpacks tuples cannot use "
                            "await; write a for loop instead: "
                            "for (a, b) in pairs do ... end for",
                            awaited.location,
                            ErrorCode.PARSE_INVALID_SYNTAX,
                        )
                    first_expr = self._unpack_loop_value(variable, pattern, first_expr)
                    if condition is not None:
                        condition = self._unpack_loop_value(
                            variable, pattern, condition
                        )
                comprehension = ListComprehension(
                    location=location,
                    element_expr=first_expr,
                    variable=variable,
                    var_type=var_type,
                    iterable=iterable,
                    condition=condition,
                )
                if pattern is None:
                    comprehension._name_location = variable_location
                return comprehension

            # Regular list literal
            elements: list[Expression] = [first_expr]
            while self._current_type is TokenType.COMMA:
                self._advance()
                elements.append(self._parse_expression())
            self._expect(TokenType.RBRACKET)
            return ListLiteral(location=location, elements=elements)

        # Lambda: fn(params) -> expr  OR  fn(params) do ... end fn
        if current_type is TokenType.FN:
            self._advance()
            self._reject_bare_lambda_parameters()
            self._expect(TokenType.LPAREN)
            params = self._parse_parameter_list(allow_inferred_types=True)
            self._expect(TokenType.RPAREN)
            return_type = None
            if self._current_type is TokenType.COLON:
                self._reject_lambda_result_type()

            if self._current_type is TokenType.DO:
                self._advance()
                # Block lambda: fn(params) do ... end fn
                block_body = self._parse_statement_list()
                self._expect_end(TokenType.FN)
                return LambdaExpr(
                    location=location,
                    params=params,
                    return_type=return_type,
                    block_body=block_body,
                )
            else:
                # Expression lambda: fn(params) -> expr
                self._expect(
                    TokenType.ARROW,
                    "Expected '->' or 'do' after lambda parameter list",
                )
                self._reject_statements_after_arrow()
                body = self._parse_expression()
                return LambdaExpr(
                    location=location,
                    params=params,
                    return_type=return_type,
                    body=body,
                )

        # Typed hole: ?name: Type
        if current_type is TokenType.QUESTION:
            self._advance()
            name = self._expect(TokenType.IDENTIFIER).value
            self._expect(TokenType.COLON)
            hole_type = self._parse_type()
            constraint = None
            if self._current_type is TokenType.WHERE:
                self._advance()
                constraint = self._parse_expression()
            return TypedHole(
                location=location, name=name, hole_type=hole_type, constraint=constraint
            )

        # Match expression (inline): match expr with ... end match
        if current_type is TokenType.IF:
            return self._parse_if_expression()

        if current_type is TokenType.MATCH:
            return self._parse_match_expression()

        # Grouping or tuple: (expr) or (expr, expr, ...)
        if current_type is TokenType.LPAREN:
            opener = self.pos
            self._advance()
            if self._current_type is TokenType.RPAREN:
                # Empty tuple / unit
                self._expect(TokenType.RPAREN)
                return TupleExpr(location=location, elements=[])

            first = self._parse_expression()
            self._reject_typed_lambda_parameters(opener)
            if self._current_type is TokenType.COMMA:
                self._advance()
                # Tuple (possibly single-element via trailing comma: (x,))
                elements = [first]
                if self._current_type is not TokenType.RPAREN:
                    elements.append(self._parse_expression())
                    while self._current_type is TokenType.COMMA:
                        self._advance()
                        if self._current_type is TokenType.RPAREN:
                            break
                        elements.append(self._parse_expression())
                self._reject_typed_lambda_parameters(opener)
                self._expect(TokenType.RPAREN)
                return TupleExpr(location=location, elements=elements)
            else:
                # Grouping
                self._expect(TokenType.RPAREN)
                return first

        self._reject_spread()
        infix = self.pos > 0 and self._at_double(TokenType.PLUS, -1)
        if infix or self._at_double(TokenType.PLUS, 0):
            operator = self._peek(-1 if infix else 0).location
            operand = self._peek(1)
            # At the start or end of its line it may be `++i` or `i++`.
            if (
                infix
                and self._peek(-2).location.line == operator.line
                and operand.type in _OPERAND_STARTS
                and operand.location.line == operator.line
            ):
                raise ParseError(
                    "Geno concatenates with '+'; '++' is not an operator",
                    operator,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                    (replace_fix(operator, "++", "+"),),
                )
            raise ParseError(
                "Geno has no '++': add 1 in a statement of its own, i += 1, or "
                "concatenate with '+'",
                operator,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        if self._current_type in _NAME_LIKE_KEYWORDS:
            self._reject_reserved_name()
        if self._current_type is TokenType.RBRACKET:
            self._reject_misspelled_return()
        raise self._error(
            f"Expected expression (e.g., a value, variable, or function call), "
            f"got {token_type_to_str(self._current().type)}"
        )

    def _parse_map_literal(self) -> MapLiteral:
        """Parse `{key: value, ...}`; `{}` is the empty map."""
        location = self._current().location
        opening = self.pos
        self._expect(TokenType.LBRACE)
        if (
            self._check(TokenType.DOT)
            and self._peek(1).type is TokenType.DOT
            and self._peek(2).type is TokenType.DOT
        ):
            self._reject_braced_record_update(location, spread=True)
        entries: list[MapEntry] = []
        while not self._check(TokenType.RBRACE):
            key_token = self._current()
            key_start = self._token_start(key_token)
            if (
                key_token.type in _NAME_LIKE_KEYWORDS
                and self._peek(1).type is TokenType.COLON
            ):
                # JavaScript's `{ type: 1 }`.
                quoted = f'"{key_token.value}"'
                self._advance()
                raise ParseError(
                    f"A text key of a map goes in quotes: write {quoted}",
                    key_token.location,
                    ErrorCode.PARSE_EXPECTED_TOKEN,
                    (replace_fix(key_token.location, key_token.value, quoted),),
                )
            key = self._parse_expression()
            if not entries:
                if self._check(TokenType.WITH):
                    self._reject_braced_record_update(location, target_start=key_start)
                self._reject_braced_comprehension(opening, None)
            colon = self._expect(
                TokenType.COLON, "Expected ':' between a map key and its value"
            )
            value = self._parse_expression()
            if not entries:
                self._reject_braced_comprehension(opening, colon)
            entries.append(MapEntry(key=key, value=value))
            if not self._match(TokenType.COMMA):
                break
        self._expect(TokenType.RBRACE, "Expected ',' or '}' in a map literal")
        return MapLiteral(location=location, entries=entries)

    def _reject_braced_record_update(
        self,
        open_location: SourceLocation,
        *,
        target_start: SourceLocation | None = None,
        spread: bool = False,
    ) -> NoReturn:
        """``{ p with x = 5 }`` (F#, OCaml) and ``{ ...p, x: 5 }`` (JavaScript)
        update a record; Geno writes ``p with (x: 5)``.

        With ``spread``, the current token is the ``...``; otherwise the
        target has been read from ``target_start`` and ``with`` is current.
        """
        if spread or target_start is None:
            for _dot in range(3):
                self._advance()
            target_start = self._token_start(self._current())
            self._parse_expression()
            target_end = self._current().location
            self._match(TokenType.COMMA)
            self._reject_spread_in_map(
                open_location, self._source_between(target_start, target_end)
            )
        else:
            target_end = self._current().location
            self._advance()  # `with`
        target = self._source_between(target_start, target_end)
        fields, _base, close = self._parse_braced_fields()
        updates = self._field_list(fields)
        text = (
            None
            if target is None or updates is None
            else f"{target.strip()} with ({updates})"
        )
        raise ParseError(
            "Geno writes a record update as value with (field: new_value), "
            "as in p with (x: 5)",
            open_location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            self._rewrite_fix("Write it with 'with (...)'", open_location, close, text),
        )

    def _brace_opens_block(self) -> bool:
        """The ``{`` after a type name opens the block of ``if x == Done {``.

        That is, it ends the condition or value of an `if`, `while`, `for` or
        `match`, outside brackets. ``{ field: value`` and ``{ ..base`` start no
        block, and neither does a ``{`` whose ``}`` the block's opening follows.
        """
        first, second = self._peek(1).type, self._peek(2).type
        if (first is TokenType.IDENTIFIER and second is TokenType.COLON) or (
            first is TokenType.DOT and second is TokenType.DOT
        ):
            return False
        depth = 0
        for index in range(self.pos, self._tokens_len):
            kind = self.tokens[index].type
            if kind is TokenType.LBRACE:
                depth += 1
            elif kind is TokenType.RBRACE:
                depth -= 1
                if depth == 0:
                    if self.tokens[index + 1].type in _BLOCK_OPENERS:
                        return False
                    break
        depth = 0
        for index in range(self.pos - 1, -1, -1):
            kind = self.tokens[index].type
            if kind in _CLOSING_BRACKETS:
                depth += 1
            elif kind in _OPENING_BRACKETS:
                depth -= 1
                if depth < 0:
                    return False
            elif depth == 0:
                if kind in _HEADER_KEYWORDS:
                    return index == 0 or self.tokens[index - 1].type is not (
                        TokenType.END
                    )
                if kind in _HEADER_ENDS:
                    return False
        return False

    def _reject_struct_literal(self, name: Token) -> NoReturn:
        """``Point { x: 1, y: 2 }`` (Rust, Swift) builds a record; Geno calls
        the constructor, ``Point(x: 1, y: 2)``."""
        self._advance()  # `{`
        fields, base, close = self._parse_braced_fields(shorthand=True)
        args = self._field_list(fields)
        if args is None:
            text = None
        elif base is not None:
            # `Point { x: 1, ..p }` is `p` with `x` changed.
            text = f"{base.strip()} with ({args})"
        else:
            text = f"{name.value}({args})"
        raise ParseError(
            f"Geno builds a record by calling its constructor: "
            f"{name.value}(field: value, ...)",
            name.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            self._rewrite_fix(f"Write {name.value}(...)", name.location, close, text),
        )

    def _parse_if_expression(self) -> MatchExpr:
        """Parse `if c then a else if d then b else e end if` as a value.

        It is the match `match c with | true -> a | false -> ... end match`,
        which every later pass and backend already handles.
        """
        branches = [self._parse_if_value_branch()]
        while self._check(TokenType.IF):
            branches.append(self._parse_if_value_branch())
        value = self._parse_expression()
        while branches:
            conditions = list(
                takewhile(lambda branch: branch.patterns is None, reversed(branches))
            )
            if len(conditions) > _MAX_NESTED_CONDITIONS:
                del branches[-len(conditions) :]
                value = self._if_expression_from_conditions(conditions[::-1], value)
            else:
                value = self._if_expression(branches.pop(), value)
        self._expect_end(TokenType.IF)
        assert isinstance(value, MatchExpr)
        return value

    def _parse_if_value_branch(self) -> _IfValueBranch:
        """Parse `if c then a else`, or `if let PATTERN = v then a else`."""
        location = self._current().location
        self._expect(TokenType.IF)
        patterns: list[Pattern] | None = None
        if self._match(TokenType.LET):
            # `if let PATTERN = value then a else b end if`: a match on the
            # pattern, with the else branch as the arm for everything else.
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
        value = self._parse_expression()
        if not self._match(TokenType.ELSE):
            raise self._error(
                "An if expression needs an else branch, because it must produce "
                "a value: if condition then a else b end if"
            )
        return _IfValueBranch(location, patterns, condition, value)

    def _if_expression(
        self, branch: _IfValueBranch, else_value: Expression
    ) -> MatchExpr:
        then_value = branch.value
        otherwise = else_value.location
        if branch.patterns is not None:
            arms = self._or_pattern_arms(
                branch.patterns,
                None,
                [ReturnStatement(location=then_value.location, value=then_value)],
                then_value.location,
            )
            arms.append(_if_arm(WildcardPattern(location=otherwise), else_value))
        else:
            arms = [
                _if_arm(
                    LiteralPattern(location=then_value.location, value=True), then_value
                ),
                _if_arm(LiteralPattern(location=otherwise, value=False), else_value),
            ]
        expr = MatchExpr(
            location=branch.location, scrutinee=branch.condition, arms=arms
        )
        expr.from_if = branch.patterns is None
        expr.from_if_let = branch.patterns is not None
        return expr

    @staticmethod
    def _if_expression_from_conditions(
        branches: list[_IfValueBranch], else_value: Expression
    ) -> MatchExpr:
        """`match true with | _ when c -> a | _ when d -> b | _ -> e end match`."""
        arms = [
            _if_arm(
                WildcardPattern(location=branch.value.location),
                branch.value,
                branch.condition,
            )
            for branch in branches
        ]
        arms.append(_if_arm(WildcardPattern(location=else_value.location), else_value))
        location = branches[0].location
        expr = MatchExpr(
            location=location,
            scrutinee=BooleanLiteral(location=location, value=True),
            arms=arms,
        )
        expr.from_if = True
        return expr

    def _parse_match_expression(self) -> MatchExpr:
        """Parse inline match expression."""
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
            # For expression context, the body is a single expression
            body_expr = self._parse_expression()
            body: list[Statement] = [
                ReturnStatement(location=body_expr.location, value=body_expr)
            ]
            arms.extend(self._or_pattern_arms(patterns, guard, body, arm_location))

        self._reject_case_arm()
        if not arms:
            raise self._error(
                "Match must have at least one arm (each arm starts with '|')"
            )

        next_arm = self._next_arm(arms)
        self._expect_end(TokenType.MATCH)

        expression = MatchExpr(location=location, scrutinee=scrutinee, arms=arms)
        expression._next_arm = next_arm
        return expression
