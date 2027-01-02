"""
Geno Parser — Pattern parsing mixin
======================================

Contains PatternParserMixin with pattern parsing methods.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import fields, is_dataclass
from typing import cast

from .ast_nodes import (
    AwaitExpr,
    ConstructorPattern,
    Expression,
    Identifier,
    InferredType,
    LambdaExpr,
    ListPattern,
    LiteralPattern,
    MatchArm,
    MatchExpr,
    MatchStatement,
    Pattern,
    RestPattern,
    ReturnStatement,
    Statement,
    TuplePattern,
    TypeAnnotation,
    VariablePattern,
    WildcardPattern,
)
from .diagnostics import ErrorCode, Fix, insert_fix
from .parser_base import ParseError
from .parser_foreign import ForeignSyntaxMixin
from .tokens import SourceLocation, TokenType, token_type_to_str


def _pattern_bindings(pattern: Pattern) -> Iterator[VariablePattern | RestPattern]:
    """The parts of *pattern* that bind a name, from left to right."""
    if isinstance(pattern, VariablePattern) or (
        isinstance(pattern, RestPattern) and pattern.name
    ):
        yield pattern
    elif isinstance(pattern, ConstructorPattern):
        for child in pattern.subpatterns:
            yield from _pattern_bindings(child)
    elif isinstance(pattern, (ListPattern, TuplePattern)):
        for child in pattern.elements:
            yield from _pattern_bindings(child)


def pattern_bound_names(pattern: Pattern) -> set[str]:
    """The variable names *pattern* binds."""
    return {cast(str, binding.name) for binding in _pattern_bindings(pattern)}


def repeated_pattern_bindings(
    pattern: Pattern,
) -> list[VariablePattern | RestPattern]:
    """The parts of *pattern* whose name an earlier part already binds."""
    seen: set[str | None] = set()
    repeated = []
    for binding in _pattern_bindings(pattern):
        if binding.name in seen:
            repeated.append(binding)
        seen.add(binding.name)
    return repeated


def first_await(node: object) -> AwaitExpr | None:
    """The first ``await`` in ``node`` outside a nested lambda, if any."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, AwaitExpr):
            return current
        if isinstance(current, LambdaExpr):
            continue
        if isinstance(current, list | tuple):
            stack.extend(reversed(current))
        elif is_dataclass(current) and not isinstance(current, type):
            stack.extend(
                reversed(
                    [
                        getattr(current, item.name)
                        for item in fields(current)
                        if item.name != "location"
                    ]
                )
            )
    return None


def _binds_only(pattern: Pattern) -> bool:
    """Whether ``pattern`` matches every value of its tuple type."""
    if isinstance(pattern, VariablePattern | WildcardPattern):
        return True
    if isinstance(pattern, TuplePattern):
        return all(_binds_only(element) for element in pattern.elements)
    return False


class PatternParserMixin(ForeignSyntaxMixin):
    """Mixin providing pattern parsing methods for the Parser."""

    def _parse_loop_binding(
        self,
    ) -> tuple[str, TypeAnnotation, TuplePattern | None]:
        """Parse what a ``for`` loop or comprehension binds before ``in``.

        Either a name (``x``, ``x: Int``) or a tuple of names that unpacks
        each element (``(i, x)``, ``(k, (a, b))``). For a tuple, the loop
        binds a fresh synthetic name, and the returned pattern unpacks
        it: ``for (i, x) in xs`` is ``for item in xs`` whose body starts
        with ``match item with | (i, x) -> ...``.
        """
        start = self._current()
        first_end = self._loop_pattern_end(0)
        if first_end is not None and self._peek(first_end).type is TokenType.COMMA:
            self._reject_unparenthesized_loop_names(first_end)
        if start.type is TokenType.LPAREN:
            pattern = self._parse_pattern()
            if not isinstance(pattern, TuplePattern) or not _binds_only(pattern):
                raise ParseError(
                    "A loop unpacks each element into names, as in (i, x); "
                    "use match in the loop body to test the element",
                    pattern.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )
            location = start.location
            var_type: TypeAnnotation = InferredType(location=location)
            if self._match(TokenType.COLON):
                var_type = self._parse_type()
            while True:
                self._synthetic_names[0] += 1
                name = f"_geno_item_{self._synthetic_names[0]}"
                if name not in self._loop_binding_reserved:
                    return name, var_type, pattern
        variable_token = self._expect(TokenType.IDENTIFIER, "Expected variable name")
        var_type = InferredType(location=variable_token.location)
        if self._match(TokenType.COLON):
            var_type = self._parse_type()
        return variable_token.value, var_type, None

    def _loop_pattern_end(self, offset: int) -> int | None:
        """The token offset just past a loop pattern that starts at ``offset``.

        A loop pattern is a name, ``_``, or a tuple of two or more loop
        patterns, as in ``(i, (x, _))``; ``None`` when none starts there. The
        tokens are only looked at, not consumed.
        """
        # The number of elements so far in each tuple left open.
        open_tuples: list[int] = []
        while True:
            # One element: the tuples it opens, then a name or `_`.
            while self._peek(offset).type is TokenType.LPAREN:
                open_tuples.append(0)
                offset += 1
            if self._peek(offset).type not in (
                TokenType.IDENTIFIER,
                TokenType.UNDERSCORE,
            ):
                return None
            offset += 1
            if open_tuples:
                open_tuples[-1] += 1
            # The tuples it closes, each an element of the one around it.
            while open_tuples and self._peek(offset).type is TokenType.RPAREN:
                if open_tuples.pop() < 2:
                    return None  # `(i)` is not a tuple pattern
                offset += 1
                if open_tuples:
                    open_tuples[-1] += 1
            if not open_tuples:
                return offset
            if self._peek(offset).type is not TokenType.COMMA:
                return None
            offset += 1

    def _reject_unparenthesized_loop_names(self, first_end: int) -> None:
        """``for i, x in pairs`` is Python; Geno writes ``for (i, x) in pairs``.

        ``first_end`` is the offset of the comma after the first pattern. The
        fix parenthesizes the whole list up to ``in`` (``for i, (x, y) in``,
        ``for _, s in``), and is offered only when every element is a loop
        pattern, so the fixed loop parses.
        """
        first = self._current()
        end: int | None = first_end
        while end is not None and self._peek(end).type is TokenType.COMMA:
            end = self._loop_pattern_end(end + 1)
        fixes: tuple[Fix, ...] = ()
        if end is not None and self._peek(end).type is TokenType.IN:
            after_last = self._token_end(self._peek(end - 1))
            fixes = (
                insert_fix(
                    "Add parentheses", [(first.location, "("), (after_last, ")")]
                ),
            )
        raise ParseError(
            "A loop that unpacks each element writes the names in "
            "parentheses: for (i, x) in ...",
            first.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    @staticmethod
    def _unpack_loop_body(
        name: str, pattern: TuplePattern, body: list[Statement]
    ) -> list[Statement]:
        """The loop body that unpacks the element bound to ``name`` first."""
        location = pattern.location
        return [
            MatchStatement(
                location=location,
                scrutinee=Identifier(location=location, name=name),
                arms=[MatchArm(pattern=pattern, body=body, location=location)],
            )
        ]

    @staticmethod
    def _unpack_loop_value(
        name: str, pattern: TuplePattern, value: Expression
    ) -> MatchExpr:
        """``value`` evaluated with ``pattern`` bound from the element ``name``."""
        location = pattern.location
        return MatchExpr(
            location=value.location,
            scrutinee=Identifier(location=location, name=name),
            arms=[
                MatchArm(
                    pattern=copy.deepcopy(pattern),
                    body=[ReturnStatement(location=value.location, value=value)],
                    location=location,
                )
            ],
        )

    def _parse_arm_patterns(self) -> list[Pattern]:
        """Parse a match arm's pattern, or its `|`-separated alternatives.

        `| Red | Green -> ...` matches either; every alternative must bind
        the same names, so the arm body sees the same variables either way.
        """
        patterns = [self._parse_pattern()]
        while self._check(TokenType.BAR):
            self._advance()
            patterns.append(self._parse_pattern())
        expected = pattern_bound_names(patterns[0])
        for alternative in patterns[1:]:
            names = pattern_bound_names(alternative)
            if names != expected:
                raise ParseError(
                    "Every alternative of an or-pattern must bind the same names: "
                    f"the first binds {_describe_names(expected)}, this one binds "
                    f"{_describe_names(names)}",
                    alternative.location,
                )
        return patterns

    @staticmethod
    def _or_pattern_arms(
        patterns: list[Pattern],
        guard: Expression | None,
        body: list[Statement],
        location: SourceLocation,
    ) -> list[MatchArm]:
        """One arm per alternative, each with its own copy of guard and body."""
        arms = [
            MatchArm(pattern=patterns[0], body=body, location=location, guard=guard)
        ]
        for alternative in patterns[1:]:
            arms.append(
                MatchArm(
                    pattern=alternative,
                    body=copy.deepcopy(body),
                    location=location,
                    guard=copy.deepcopy(guard),
                )
            )
        return arms

    def _rest_of_fields_starts(self) -> bool:
        """Whether the next tokens are ``..``, written with two or three dots."""
        return self._check(TokenType.DOT) and self._peek(1).type is TokenType.DOT

    def _named_field_pattern_starts(self) -> bool:
        """Whether a constructor pattern continues with ``name: pattern`` or ``..``."""
        if self._rest_of_fields_starts():
            return True
        return (
            self._check(TokenType.IDENTIFIER) and self._peek(1).type is TokenType.COLON
        )

    def _parse_named_field_patterns(
        self, constructor: str
    ) -> tuple[list[str], list[Pattern], bool, list[SourceLocation]]:
        """Parse ``port: p, host: _, ..`` up to the closing parenthesis.

        Fields may come in any order, each at most once. ``..`` ignores the
        fields that are not named and must come last. The last item returned
        is where each name is written.
        """
        names: list[str] = []
        locations: list[SourceLocation] = []
        patterns: list[Pattern] = []
        while True:
            if self._rest_of_fields_starts():
                self._advance()
                self._advance()
                self._match(TokenType.DOT)  # `...` is accepted as well
                if not self._check(TokenType.RPAREN):
                    raise self._error(
                        "'..' ignores the remaining fields, so it comes last "
                        f"in a {constructor} pattern"
                    )
                return names, patterns, True, locations
            if not (
                self._check(TokenType.IDENTIFIER)
                and self._peek(1).type is TokenType.COLON
            ):
                raise self._error(
                    f"A {constructor} pattern names all of its fields or none: "
                    "write every field as name: pattern, or list them all in order"
                )
            name_token = self._advance()
            if name_token.value in names:
                raise ParseError(
                    f"Field '{name_token.value}' appears twice in this "
                    f"{constructor} pattern",
                    name_token.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )
            self._expect(TokenType.COLON)
            names.append(name_token.value)
            locations.append(name_token.location)
            if self._check(TokenType.COMMA, TokenType.RPAREN):
                patterns.append(
                    VariablePattern(location=name_token.location, name=name_token.value)
                )
            else:
                patterns.append(self._parse_pattern())
            if not self._match(TokenType.COMMA):
                return names, patterns, False, locations
            if self._check(TokenType.RPAREN):
                return names, patterns, False, locations

    def _parse_pattern_element(self) -> Pattern:
        """Parse a pattern element, including rest patterns (...)."""
        location = self._current().location
        # Rest pattern: ...name or ...
        if (
            self._check(TokenType.DOT)
            and self._peek(1).type == TokenType.DOT
            and self._peek(2).type == TokenType.DOT
        ):
            self._advance()  # consume first .
            self._advance()  # consume second .
            self._advance()  # consume third .
            name = None
            name_location = self._current().location
            if self._check(TokenType.IDENTIFIER):
                name = self._advance().value
            rest = RestPattern(location=location, name=name)
            rest._name_location = name_location
            return rest
        return self._parse_pattern()

    def _parse_pattern(self) -> Pattern:
        """Parse a pattern for matching."""
        self._nesting_depth += 1
        try:
            if self._nesting_depth > self.MAX_NESTING_DEPTH:
                raise ParseError(
                    f"Pattern nesting too deep (>{self.MAX_NESTING_DEPTH})",
                    self._current().location,
                )
            return self._parse_pattern_unchecked()
        finally:
            self._nesting_depth -= 1

    def _parse_pattern_unchecked(self) -> Pattern:
        """Parse a pattern after depth has already been checked."""
        location = self._current().location

        # Wildcard: _
        if self._match(TokenType.UNDERSCORE):
            return WildcardPattern(location=location)

        # List pattern: [], [x, ...rest]
        if self._match(TokenType.LBRACKET):
            elements: list[Pattern] = []
            if not self._check(TokenType.RBRACKET):
                elements.append(self._parse_pattern_element())
                while self._match(TokenType.COMMA):
                    elements.append(self._parse_pattern_element())
            self._expect(TokenType.RBRACKET)
            # Spec §8.6: rest pattern may appear at most once per list.
            if sum(isinstance(e, RestPattern) for e in elements) > 1:
                raise self._error(
                    "List pattern may contain at most one rest ('...') element"
                )
            return ListPattern(location=location, elements=elements)

        # Tuple pattern: (a, b), (x, _, z)
        if self._match(TokenType.LPAREN):
            tuple_elements: list[Pattern] = []
            if not self._check(TokenType.RPAREN):
                tuple_elements.append(self._parse_pattern())
                while self._match(TokenType.COMMA):
                    tuple_elements.append(self._parse_pattern())
            self._expect(TokenType.RPAREN)
            if len(tuple_elements) < 2:
                raise self._error(
                    "Tuple pattern needs at least two elements (e.g. '(a, b)'); "
                    "bind the whole value with a plain name instead"
                )
            return TuplePattern(location=location, elements=tuple_elements)

        # Constructor pattern: SomeConstructor or SomeConstructor(p1, p2)
        if self._check(TokenType.TYPE_IDENTIFIER):
            constructor = self._advance().value
            if (
                self._check(TokenType.DOT)
                and self._peek(1).type is TokenType.TYPE_IDENTIFIER
            ):
                self._advance()
                self._reject_qualified_name()
            subpatterns: list[Pattern] = []
            field_names: list[str] | None = None
            ignores_rest = False
            name_locations: list[SourceLocation] = []
            if self._match(TokenType.LPAREN):
                if self._named_field_pattern_starts():
                    field_names, subpatterns, ignores_rest, name_locations = (
                        self._parse_named_field_patterns(constructor)
                    )
                elif not self._check(TokenType.RPAREN):
                    subpatterns.append(self._parse_pattern())
                    while self._match(TokenType.COMMA):
                        if self._named_field_pattern_starts():
                            raise self._error(
                                f"A {constructor} pattern names all of its fields "
                                "or none: write every field as name: pattern, or "
                                "list them all in order"
                            )
                        subpatterns.append(self._parse_pattern())
                self._expect(TokenType.RPAREN)
            pattern = ConstructorPattern(
                location=location,
                constructor=constructor,
                subpatterns=subpatterns,
                field_names=field_names,
                ignores_rest=ignores_rest,
            )
            pattern._field_name_locations = tuple(name_locations)
            return pattern

        # Variable pattern: x
        if self._check(TokenType.IDENTIFIER):
            name = self._advance().value
            return VariablePattern(location=location, name=name)

        # Literal patterns
        if self._check(TokenType.INTEGER):
            value = self._advance().value
            return LiteralPattern(location=location, value=value)
        if self._check(TokenType.FLOAT):
            value = self._advance().value
            return LiteralPattern(location=location, value=value)
        if self._check(TokenType.STRING):
            value = self._advance().value
            return LiteralPattern(location=location, value=value)
        if self._check(TokenType.TRUE, TokenType.FALSE):
            value = self._advance().type == TokenType.TRUE
            return LiteralPattern(location=location, value=value)

        self._reject_reserved_name()
        raise self._error(
            f"Expected match pattern (e.g., a literal, variable name, constructor, or '_' wildcard), "
            f"got {token_type_to_str(self._current().type)}"
        )


def _describe_names(names: set[str]) -> str:
    return ", ".join(f"'{name}'" for name in sorted(names)) if names else "nothing"
