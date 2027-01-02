"""
Geno Parser — Type parsing mixin
==================================

Contains TypeParserMixin with type definition and type annotation parsing methods.
"""

from __future__ import annotations

from typing import NoReturn

from .ast_nodes import (
    Expression,
    FunctionType,
    SimpleType,
    TypeAlias,
    TypeAnnotation,
    TypeDef,
    TypeVariant,
)
from .diagnostics import ErrorCode, Fix, TextEdit
from .parser_base import ParseError
from .parser_foreign import ForeignSyntaxMixin
from .tokens import SourceLocation, Token, TokenType, token_type_to_str


class TypeParserMixin(ForeignSyntaxMixin):
    """Mixin providing type parsing methods for the Parser."""

    def _parse_type_def(self) -> TypeAlias | TypeDef:
        """Parse a type definition or type alias."""
        location = self._current().location
        self._expect(TokenType.TYPE)

        name_token = self._expect(TokenType.TYPE_IDENTIFIER, "Expected type name")
        name = name_token.value

        # Optional type parameters
        type_params: list[Token] = []
        if self._match(TokenType.LBRACKET):
            type_params.append(self._expect(TokenType.TYPE_IDENTIFIER))
            while self._match(TokenType.COMMA):
                type_params.append(self._expect(TokenType.TYPE_IDENTIFIER))
            self._expect(TokenType.RBRACKET)

        self._expect(TokenType.ASSIGN)

        definition = self._parse_type_body(
            location, name, [param.value for param in type_params]
        )
        definition._name_location = name_token.location
        definition._type_param_locations = tuple(
            param.location for param in type_params
        )
        return definition

    def _parse_type_body(
        self, location: SourceLocation, name: str, type_params: list[str]
    ) -> TypeAlias | TypeDef:
        """Parse what follows the ``=`` of a type definition or alias."""

        # Optional leading '|' before the first variant, so the idiomatic
        # functional layout parses:
        #     type Tx =
        #         | Deposit(amount: Int)
        #         | Withdraw(amount: Int)
        # A leading bar only ever introduces variants, so it also settles the
        # alias-vs-ADT disambiguation below.
        if self._match(TokenType.BAR):
            variants = [self._parse_type_variant()]
            while self._match(TokenType.BAR):
                variants.append(self._parse_type_variant())
            return TypeDef(
                location=location,
                name=name,
                type_params=type_params,
                variants=variants,
            )

        # Disambiguate: type alias vs algebraic data type
        # Alias if RHS starts with '(' (function type) or 'TypeId[' (parameterized type)
        if self._check(TokenType.LPAREN):
            # Function type: type Predicate = (Int) -> Bool
            target_type = self._parse_type()
            return TypeAlias(
                location=location,
                name=name,
                type_params=type_params,
                target_type=target_type,
            )
        if (
            self._check(TokenType.TYPE_IDENTIFIER)
            and self._peek(1).type == TokenType.LBRACKET
        ):
            # Parameterized type: type Coord = Tuple[Int, Int]
            target_type = self._parse_type()
            return TypeAlias(
                location=location,
                name=name,
                type_params=type_params,
                target_type=target_type,
            )
        if (
            self._check(TokenType.TYPE_IDENTIFIER)
            and self._peek(1).type != TokenType.LPAREN
            and self._peek(1).type != TokenType.BAR
        ):
            # Bare type alias: type Name = String
            target_type = self._parse_type()
            return TypeAlias(
                location=location,
                name=name,
                type_params=type_params,
                target_type=target_type,
            )

        if self._check(TokenType.LBRACE):
            self._reject_record_braces(name)

        # An `@json(name: ...)` attribute on the RHS always starts a variant.
        # Otherwise: algebraic data type with variants
        variants = [self._parse_type_variant()]
        while self._match(TokenType.BAR):
            variants.append(self._parse_type_variant())

        return TypeDef(
            location=location,
            name=name,
            type_params=type_params,
            variants=variants,
        )

    def _reject_record_braces(self, name: str) -> NoReturn:
        """``type Point = { x: Int }`` (TypeScript, F#) is a record type;
        Geno's is a type with one constructor, ``type Point = Point(x: Int)``.
        """
        open_brace = self._advance()
        first = self._current()
        separators: list[Token] = []
        last_type_token: Token | None = None
        while not self._check(TokenType.RBRACE, TokenType.EOF):
            self._expect(TokenType.IDENTIFIER, "Expected a field name")
            self._expect(TokenType.COLON)
            self._parse_type()
            last_type_token = self.tokens[self.pos - 1]
            separator = self._match(TokenType.COMMA, TokenType.SEMICOLON)
            if separator is None:
                break
            separators.append(separator)
        close = self._expect(TokenType.RBRACE)
        start, end = open_brace.location, close.location
        if last_type_token is None:
            edits = [TextEdit(start.line, start.column, end.line, end.column + 1, name)]
        else:
            # `{` up to the first field becomes `Point(`, and the end of the
            # last field's type through `}` (and any trailing comma) `)`. A
            # comment in either span is kept: then only the brace, and a
            # trailing separator, are replaced.
            after_brace = SourceLocation(start.line, start.column + 1, start.filename)
            opening_end = (
                first.location
                if first.location.line == start.line
                and not self._contains_comment(start, first.location)
                else after_brace
            )
            fields_end = self._token_end(last_type_token)
            after_close = SourceLocation(end.line, end.column + 1, end.filename)
            closing_start = (
                end if self._contains_comment(fields_end, after_close) else fields_end
            )
            edits = [
                TextEdit(
                    start.line,
                    start.column,
                    opening_end.line,
                    opening_end.column,
                    f"{name}(",
                ),
                TextEdit(
                    closing_start.line,
                    closing_start.column,
                    end.line,
                    end.column + 1,
                    ")",
                ),
            ]
            for sep in separators:
                position = (sep.location.line, sep.location.column)
                if position < (fields_end.line, fields_end.column):
                    replacement = "," if sep.type is TokenType.SEMICOLON else None
                elif position < (closing_start.line, closing_start.column):
                    replacement = ""  # a trailing separator the `)` edit keeps
                else:
                    replacement = None
                if replacement is not None:
                    edits.append(
                        TextEdit(
                            sep.location.line,
                            sep.location.column,
                            sep.location.line,
                            sep.location.column + 1,
                            replacement,
                        )
                    )
        raise ParseError(
            "Geno declares a record as a type with one constructor: "
            f"type {name} = {name}(field: Type, ...)",
            start,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (Fix(f"Write {name}(...)", tuple(edits)),),
        )

    def _parse_json_name_annotation(self, target_kind: str) -> str:
        """Parse ``@json(name: "...")`` on a variant or record field."""
        self._expect(TokenType.AT)
        attr = self._expect(TokenType.IDENTIFIER, "Expected annotation name after '@'")
        if attr.value != "json":
            raise self._error(
                f"Unknown annotation '@{attr.value}' on {target_kind}, expected '@json'"
            )
        self._expect(TokenType.LPAREN, "Expected '(' after '@json'")
        key = self._expect(
            TokenType.IDENTIFIER,
            f"Expected 'name' option in @json(...) on {target_kind}",
        )
        if key.value != "name":
            raise self._error(
                f"Unknown @json option '{key.value}' on {target_kind}; expected 'name'"
            )
        self._expect(TokenType.COLON, "Expected ':' after 'name' in @json(...)")
        val = self._expect(
            TokenType.STRING, "Expected string value for @json(name: ...)"
        )
        if not val.value:
            raise self._error("@json(name: ...) must not be empty")
        self._match(TokenType.COMMA)
        self._expect(TokenType.RPAREN, "Expected ')' after @json(name: ...)")
        return str(val.value)

    def _parse_type_variant(self) -> TypeVariant:
        """Parse a type variant: [@json(name: "...")] Name[(field: Type [= default], ...)]"""
        location = self._current().location
        variant_json_name: str | None = None
        if self._check(TokenType.AT):
            variant_json_name = self._parse_json_name_annotation("variant")
        name_token = self._expect(TokenType.TYPE_IDENTIFIER, "Expected variant name")
        name = name_token.value

        fields: list[tuple[str, TypeAnnotation]] = []
        field_locations: list[SourceLocation] = []
        field_defaults: dict[str, Expression] = {}
        field_json_names: dict[str, str] = {}
        if self._match(TokenType.LPAREN):
            while not self._check(TokenType.RPAREN):
                field_json_name: str | None = None
                if self._check(TokenType.AT):
                    field_json_name = self._parse_json_name_annotation("field")
                field_token = self._expect(TokenType.IDENTIFIER)
                field_name = field_token.value
                field_locations.append(field_token.location)
                self._expect(TokenType.COLON)
                field_type = self._parse_type()
                fields.append((field_name, field_type))
                if field_json_name is not None:
                    field_json_names[field_name] = field_json_name
                if self._match(TokenType.ASSIGN):
                    field_defaults[field_name] = self._parse_expression()
                if not self._match(TokenType.COMMA):
                    break

            self._expect(TokenType.RPAREN)

        variant = TypeVariant(
            name=name,
            fields=fields,
            location=location,
            field_defaults=field_defaults,
            field_json_names=field_json_names,
            json_name=variant_json_name,
        )
        variant._name_location = name_token.location
        variant._field_locations = tuple(field_locations)
        return variant

    def _parse_type(self) -> TypeAnnotation:
        """Parse a type annotation."""
        self._nesting_depth += 1
        try:
            if self._nesting_depth > self.MAX_NESTING_DEPTH:
                raise ParseError(
                    f"Type annotation nesting too deep (>{self.MAX_NESTING_DEPTH})",
                    self._current().location,
                )
            return self._parse_type_unchecked()
        finally:
            self._nesting_depth -= 1

    def _parse_type_unchecked(self) -> TypeAnnotation:
        """Parse a type annotation after depth has already been checked."""
        location = self._current().location

        # Function type: (T1, T2) -> R  or  Tuple type: (T1, T2)
        if self._check(TokenType.LPAREN):
            return self._parse_paren_type()

        # Simple type: Name or Name[T1, T2]
        if self._check(TokenType.TYPE_IDENTIFIER):
            name_token = self._advance()
            name = name_token.value
            type_params: list[TypeAnnotation] = []
            if (
                self._current_type is TokenType.DOT
                and self._peek(1).type is TokenType.TYPE_IDENTIFIER
            ):
                self._advance()
                self._reject_qualified_name()
            if (
                self._check(TokenType.LT)
                and self._current().location.line == name_token.location.line
                and self._current().location.column
                == name_token.location.column + len(name)
            ):
                self._reject_angle_type_arguments(name_token)

            if self._match(TokenType.LBRACKET):
                type_params.append(self._parse_type())
                while self._match(TokenType.COMMA):
                    type_params.append(self._parse_type())
                self._expect(TokenType.RBRACKET)

            return SimpleType(location=location, name=name, type_params=type_params)

        self._reject_lowercase_type()
        raise self._error(
            f"Expected type annotation (e.g., Int, String, List[T], or a user-defined type), "
            f"got {token_type_to_str(self._current().type)}"
        )

    def _parse_paren_type(self) -> TypeAnnotation:
        """Parse (T1, T2) -> R (function type) or (T1, T2) (tuple type)."""
        location = self._current().location
        self._expect(TokenType.LPAREN)

        inner_types: list[TypeAnnotation] = []
        if not self._check(TokenType.RPAREN):
            inner_types.append(self._parse_type())
            while self._match(TokenType.COMMA):
                inner_types.append(self._parse_type())

        self._expect(TokenType.RPAREN)

        if self._match(TokenType.ARROW):
            # Function type: (T1, T2) -> R [with effect1, effect2]
            return_type = self._parse_type()
            effects: list[str] = []
            if self._match(TokenType.WITH):
                effects = self._parse_effect_list(in_type=True)
            return FunctionType(
                location=location,
                param_types=inner_types,
                return_type=return_type,
                effects=effects,
            )

        # Tuple type: (T1, T2) — desugar to Tuple[T1, T2]
        return SimpleType(location=location, name="Tuple", type_params=inner_types)
