"""
Geno Parser
===============

Recursive descent parser for the Geno language.
Produces an Abstract Syntax Tree from a token stream.
"""

from __future__ import annotations

from typing import Any

from .ast_nodes import (
    Definition,
    EnsuresClause,
    ExampleClause,
    Expression,
    FunctionCall,
    FunctionDef,
    Identifier,
    ImplDef,
    ImportItem,
    ImportStatement,
    InferredType,
    ModuleConstant,
    Parameter,
    Program,
    RequiresClause,
    SimpleType,
    SpecBlock,
    Statement,
    TestBlock,
    TraitDef,
    TraitMethodSig,
    TupleExpr,
    TypeAnnotation,
    TypeDef,
    constant_initializer_error,
)
from .diagnostics import ErrorCode, Fix, TextEdit, insert_fix, replace_fix
from .extern import EXTERN_TARGETS, FFI, binding_error, binding_form
from .json_shape import VALID_JSON_RENAME_ALL, VALID_JSON_UNKNOWN
from .parser_base import (
    ParseError,
    ParseErrors,
)
from .parser_expressions import ExpressionParserMixin
from .parser_patterns import PatternParserMixin
from .parser_statements import StatementParserMixin
from .parser_types import TypeParserMixin
from .tokens import SourceLocation, Token, TokenType, token_type_to_str

# The keywords that start a definition.
_DEFINITION_KEYWORDS = (
    "func",
    "type",
    "trait",
    "impl",
    "test",
    "let",
    "import",
    "export",
    "async",
)


class Parser(
    ExpressionParserMixin,
    StatementParserMixin,
    TypeParserMixin,
    PatternParserMixin,
):
    """
    Recursive descent parser for Geno.

    Implements an LL(2) parser that converts a token stream into an AST.
    Features comprehensive error messages with source locations.
    Supports error recovery to report multiple errors in a single pass.

    Example:
        parser = Parser(tokens)
        program = parser.parse_program()
    """

    # =========================================================================
    # Program and Definitions
    # =========================================================================

    def parse_program(self) -> Program:
        """
        Parse a complete program.

        Uses error recovery to continue parsing after errors,
        collecting all errors for reporting at the end.
        """
        location = self._current().location
        definitions: list[Definition] = []

        while not self._check(TokenType.EOF):
            try:
                definitions.append(self._parse_definition())
            except ParseError as e:
                self._record_error(e)
                self._synchronize_to_definition()

        # If we collected any errors, attach partial results and raise
        if self.errors:
            partial = Program(location=location, definitions=definitions)
            self._add_return_type_fixes(partial)
            if len(self.errors) == 1:
                self.errors[0].partial_program = partial
                raise self.errors[0]
            err = ParseErrors(self.errors)
            err.partial_program = partial
            raise err

        return Program(location=location, definitions=definitions)

    def _add_return_type_fixes(self, partial: Program) -> None:
        """Give each "needs a return type" error the fix that writes the type
        its function's ``return`` values have, when they agree on one."""
        if not self._missing_return_types:
            return
        # The checker imports the parser, so it is imported here.
        from .typechecker import infer_return_types

        inferred = infer_return_types(partial)
        for error, annotation in self._missing_return_types:
            text = inferred.get(id(annotation))
            if text is not None:
                error.fixes = (
                    insert_fix(f"Add '-> {text}'", [(error.location, f" -> {text}")]),
                )

    def _parse_definition(self) -> Definition:
        """Parse a top-level definition (func, type, trait, impl, export, or import)."""
        untested_reason: str | None = None
        no_example = False
        json_attrs: dict[str, str] | None = None
        annotation = self._current()
        if self._check(TokenType.AT):
            attr_name, attr_val = self._parse_top_level_annotation()
            if attr_name == "untested":
                untested_reason = str(attr_val)
            elif attr_name == "no_example":
                no_example = True
            else:
                json_attrs = attr_val

        # Check for export keyword
        is_exported = False
        if self._check(TokenType.EXPORT):
            if untested_reason is not None:
                export = self._current()
                raise ParseError(
                    "@untested must come after 'export', not before",
                    export.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                    self._export_first_fix(annotation, export),
                )
            self._advance()  # consume 'export'
            is_exported = True
            if self._check(TokenType.AT):
                attr_name, attr_val = self._parse_top_level_annotation()
                if attr_name == "untested":
                    if json_attrs is not None:
                        raise self._error(
                            "@json annotation is only valid on type definitions"
                        )
                    if no_example:
                        raise self._error(
                            "Cannot combine @no_example and @untested on the same function"
                        )
                    untested_reason = str(attr_val)
                elif attr_name == "no_example":
                    if json_attrs is not None:
                        raise self._error(
                            "@json annotation is only valid on type definitions"
                        )
                    if no_example:
                        raise self._error("Duplicate @no_example annotation")
                    no_example = True
                else:
                    if json_attrs is not None:
                        raise self._error(
                            "Duplicate @json annotation on type definition"
                        )
                    if no_example:
                        raise self._error(
                            "@no_example annotation is only valid on functions"
                        )
                    json_attrs = attr_val

        if self._at_extern_def():
            # `extern` is contextual: it is a declaration word only before
            # `func` at the top level, so it stays a valid name elsewhere.
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            if untested_reason is not None:
                raise self._error(
                    "@untested is not needed on an extern function: it has no "
                    "body, so it needs no examples"
                )
            if no_example:
                raise self._error(
                    "@no_example is not needed on an extern function: it has no "
                    "body, so it needs no examples"
                )
            defn = self._parse_extern_def()
            defn.exported = is_exported
            return defn
        if (
            self._check(TokenType.IDENTIFIER)
            and self._current().value == "extern"
            and self._peek(1).type is TokenType.ASYNC
            and self._peek(2).type is TokenType.FUNC
        ):
            raise self._error("Write 'async extern func', not 'extern async func'")
        if self._check(TokenType.ASYNC):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            async_location = self._current().location
            self._advance()  # consume 'async'
            if self._at_extern_def():
                if untested_reason is not None:
                    raise self._error(
                        "@untested is not needed on an extern function: it has no "
                        "body, so it needs no examples"
                    )
                if no_example:
                    raise self._error(
                        "@no_example is not needed on an extern function: it has no "
                        "body, so it needs no examples"
                    )
                defn = self._parse_extern_def(is_async=True, location=async_location)
                defn.exported = is_exported
                return defn
            defn = self._parse_function_def(is_async=True)
            defn.untested_reason = untested_reason
            defn.no_example = no_example
            defn.exported = is_exported
            return defn
        if self._check(TokenType.FUNC):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            defn = self._parse_function_def()
            defn.untested_reason = untested_reason
            defn.no_example = no_example
            defn.exported = is_exported
            return defn
        elif self._check(TokenType.TYPE):
            if untested_reason is not None:
                raise self._error("@untested annotation is only valid on functions")
            if no_example:
                raise self._error("@no_example annotation is only valid on functions")
            type_defn = self._parse_type_def()
            if json_attrs is not None:
                if not isinstance(type_defn, TypeDef):
                    raise self._error(
                        "@json annotation is only valid on type definitions, not type aliases"
                    )
                type_defn.json_rename_all = json_attrs.get("rename_all")
                type_defn.json_unknown = json_attrs.get("unknown")
            type_defn.exported = is_exported
            return type_defn
        elif self._check(TokenType.IMPORT):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            if untested_reason is not None:
                raise self._error("@untested annotation is only valid on functions")
            if no_example:
                raise self._error("@no_example annotation is only valid on functions")
            return self._parse_import(exported=is_exported)
        elif self._check(TokenType.TRAIT):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            if untested_reason is not None:
                raise self._error("@untested annotation is only valid on functions")
            if no_example:
                raise self._error("@no_example annotation is only valid on functions")
            if is_exported:
                raise self._error("'export' on traits is not yet supported")
            return self._parse_trait_def()
        elif self._check(TokenType.IMPL):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            if untested_reason is not None:
                raise self._error("@untested annotation is only valid on functions")
            if no_example:
                raise self._error("@no_example annotation is only valid on functions")
            if is_exported:
                raise self._error("'export' cannot be used with 'impl'")
            return self._parse_impl_def()
        elif self._check(TokenType.TEST):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            if untested_reason is not None:
                raise self._error("@untested annotation is only valid on functions")
            if no_example:
                raise self._error("@no_example annotation is only valid on functions")
            if is_exported:
                raise self._error("'export' cannot be used with 'test'")
            return self._parse_test_block()
        elif self._check(TokenType.LET):
            if json_attrs is not None:
                raise self._error("@json annotation is only valid on type definitions")
            if untested_reason is not None:
                raise self._error("@untested annotation is only valid on functions")
            if no_example:
                raise self._error("@no_example annotation is only valid on functions")
            if is_exported:
                raise self._error(
                    "'export' on module constants is not yet supported; "
                    "return the value from an exported function instead"
                )
            return self._parse_module_constant()
        elif self._check(TokenType.VAR):
            raise self._error(
                "Module-level bindings must be immutable; use 'let' instead of 'var'"
            )
        else:
            self._reject_semicolon()
            self._reject_foreign_declaration()
            if self._peek(1).location.line == self._current().location.line:
                self._reject_misspelled_keyword(self.pos, _DEFINITION_KEYWORDS)
            raise self._error(
                f"Expected 'func', 'type', 'trait', 'impl', 'test', 'let', 'export', or 'import', got {token_type_to_str(self._current().type)}"
            )

    def _parse_module_constant(self) -> ModuleConstant:
        """Parse a module-level constant: let NAME[: Type] = <literal>"""
        location = self._current().location
        let_token = self._expect(TokenType.LET)
        self._reject_let_mut(let_token)
        if self._check(TokenType.LPAREN):
            raise self._error(
                "Tuple destructuring is not supported for module constants; "
                "bind each name with its own 'let'"
            )
        if self._check(TokenType.TYPE_IDENTIFIER):
            raise ParseError(
                f"Module constant '{self._current().value}' must be named in "
                f"snake_case; PascalCase and UPPER_CASE names are reserved for "
                f"types and constructors",
                self._current().location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        name_token = self._expect(TokenType.IDENTIFIER, "Expected a name after 'let'")
        name = name_token.value
        type_annotation = None
        if self._match(TokenType.COLON):
            type_annotation = self._parse_type()
        self._expect(TokenType.ASSIGN)
        value = self._parse_expression()
        reason = constant_initializer_error(value)
        if reason is not None:
            raise ParseError(
                f"Module constant '{name}' must be initialized by a literal, "
                f"but found {reason}. Move the computation into a function and "
                f"call it where the value is needed.",
                value.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        constant = ModuleConstant(
            location=location,
            name=str(name),
            type_annotation=type_annotation,
            value=value,
        )
        constant._name_location = name_token.location
        return constant

    def _export_first_fix(self, annotation: Token, export: Token) -> tuple[Fix, ...]:
        """Move ``export``, written after an annotation, before it."""
        following = self._peek(1).location
        if following.line != export.location.line:
            return ()
        return (
            Fix(
                "Write 'export' first",
                (
                    TextEdit(
                        annotation.location.line,
                        annotation.location.column,
                        annotation.location.line,
                        annotation.location.column,
                        "export ",
                    ),
                    TextEdit(
                        export.location.line,
                        export.location.column,
                        following.line,
                        following.column,
                        "",
                    ),
                ),
            ),
        )

    def _parse_top_level_annotation(self) -> tuple[str, Any]:
        """Parse a top-level annotation: ``@untested("...")``, ``@no_example``, or ``@json(...)``."""
        self._expect(TokenType.AT)
        name = self._expect(TokenType.IDENTIFIER, "Expected annotation name after '@'")
        if name.value == "untested":
            self._reject_untested_without_reason(name)
            reason = self._expect(
                TokenType.STRING, "Expected reason string in @untested()"
            )
            if not reason.value:
                raise self._error("@untested reason string must not be empty")
            self._expect(TokenType.RPAREN, "Expected ')' after reason string")
            return ("untested", str(reason.value))
        if name.value == "no_example":
            if self._check(TokenType.LPAREN):
                raise self._error(
                    "@no_example does not take arguments; "
                    'use @untested("reason") to record a reason'
                )
            return ("no_example", True)
        if name.value == "json":
            return ("json", self._parse_type_json_options())
        raise self._error(
            f"Unknown annotation '@{name.value}', "
            "expected '@untested', '@no_example', or '@json'"
        )

    def _reject_untested_without_reason(self, name: Token) -> None:
        """``@untested`` or ``@untested "why"``: the reason goes in parentheses."""
        if self._match(TokenType.LPAREN):
            return
        end = self._token_end(name)
        written = self._current()
        fixes: tuple[Fix, ...] = (
            insert_fix("Add a reason", [(end, '("no example yet")')]),
        )
        if written.type is TokenType.STRING and (
            written.location.line == name.location.line
        ):
            start, stop = written.location, self._token_source_end(written)
            fixes = ()
            if stop is not None:
                fixes = (
                    Fix(
                        "Write the reason in parentheses",
                        (
                            TextEdit(
                                start.line,
                                name.location.column + len("untested"),
                                start.line,
                                start.column,
                                "(",
                            ),
                            TextEdit(
                                stop.line, stop.column, stop.line, stop.column, ")"
                            ),
                        ),
                    ),
                )
        raise ParseError(
            "Expected '(' after '@untested': it takes a reason, as in "
            '@untested("reads a file")',
            name.location,
            ErrorCode.PARSE_EXPECTED_TOKEN,
            fixes,
        )

    def _parse_type_json_options(self) -> dict[str, str]:
        """Parse type-level ``@json(rename_all: "...", unknown: "...")``."""
        self._expect(TokenType.LPAREN, "Expected '(' after '@json'")
        if self._check(TokenType.RPAREN):
            raise self._error(
                "@json(...) requires at least one option: rename_all or unknown"
            )
        options: dict[str, str] = {}
        while True:
            key_tok = self._expect(
                TokenType.IDENTIFIER,
                "Expected option name in @json(...) ('rename_all' or 'unknown')",
            )
            key = str(key_tok.value)
            if key not in ("rename_all", "unknown"):
                raise self._error(
                    f"Unknown @json option '{key}' on type definition; "
                    "expected 'rename_all' or 'unknown'"
                )
            if key in options:
                raise self._error(f"Duplicate @json option '{key}'")
            self._expect(TokenType.COLON, f"Expected ':' after '{key}' in @json(...)")
            val_tok = self._expect(
                TokenType.STRING,
                f"Expected string value for @json option '{key}'",
            )
            val = str(val_tok.value)
            if key == "rename_all" and val not in VALID_JSON_RENAME_ALL:
                allowed = ", ".join(f'"{item}"' for item in VALID_JSON_RENAME_ALL)
                raise self._error(
                    f'Invalid @json rename_all value "{val}"; expected one of {allowed}'
                )
            if key == "unknown" and val not in VALID_JSON_UNKNOWN:
                allowed = ", ".join(f'"{item}"' for item in VALID_JSON_UNKNOWN)
                raise self._error(
                    f'Invalid @json unknown value "{val}"; expected one of {allowed}'
                )
            options[key] = val
            if not self._match(TokenType.COMMA):
                break
            if self._check(TokenType.RPAREN):
                break
        self._expect(TokenType.RPAREN, "Expected ')' after @json options")
        return options

    def _parse_import(self, *, exported: bool = False) -> ImportStatement:
        """Parse:
        - ``[export] import ModuleName``
        - ``import ModuleName as Alias``
        - ``[export] import ModuleName (item1, item2 as alias2, ...)``
        """
        location = self._current().location
        self._expect(TokenType.IMPORT)
        if self._check(TokenType.IDENTIFIER):
            # `import math` (Python): module names are PascalCase, like files.
            written = self._current()
            module = written.value[:1].upper() + written.value[1:]
            raise ParseError(
                f"Module names are PascalCase: write 'import {module}', "
                f"not 'import {written.value}'",
                written.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
                (replace_fix(written.location, written.value, module),),
            )
        name = self._expect(
            TokenType.TYPE_IDENTIFIER, "Expected module name (PascalCase)"
        )
        if self._check(TokenType.DOT):
            self._reject_dotted_import(name)
        alias: str | None = None
        items: list[ImportItem] | None = None
        if self._check(TokenType.IDENTIFIER) and self._current().value == "as":
            if exported:
                raise self._error(
                    "Cannot use 'export import' with a module alias; re-export "
                    "specific items with 'export import Module (item)' or all "
                    "exports with 'export import Module'"
                )
            self._advance()  # consume 'as'
            alias_tok = self._expect(
                TokenType.TYPE_IDENTIFIER, "Expected alias name (PascalCase) after 'as'"
            )
            alias = alias_tok.value
            if self._check(TokenType.LPAREN):
                raise self._error(
                    "Cannot combine a module alias ('as') with selective imports '(...)'"
                )
        elif self._match(TokenType.LPAREN):
            if self._check(TokenType.RPAREN):
                raise self._error(
                    f"Selective import list for module '{name.value}' cannot be empty"
                )
            items = []
            seen_local: set[str] = set()
            while True:
                if self._check(TokenType.IDENTIFIER):
                    item_tok = self._advance()
                    is_type_item = False
                elif self._check(TokenType.TYPE_IDENTIFIER):
                    item_tok = self._advance()
                    is_type_item = True
                else:
                    raise self._error(
                        "Expected exported function, type, or constructor name "
                        f"in selective import from '{name.value}'"
                    )
                item_alias: str | None = None
                if self._check(TokenType.IDENTIFIER) and self._current().value == "as":
                    self._advance()
                    if is_type_item:
                        alias_tok = self._expect(
                            TokenType.TYPE_IDENTIFIER,
                            f"Expected PascalCase alias after 'as' for '{item_tok.value}'",
                        )
                    else:
                        alias_tok = self._expect(
                            TokenType.IDENTIFIER,
                            f"Expected snake_case alias after 'as' for '{item_tok.value}'",
                        )
                    item_alias = str(alias_tok.value)
                local_name = (
                    item_alias if item_alias is not None else str(item_tok.value)
                )
                if local_name in seen_local:
                    raise ParseError(
                        f"Duplicate imported name '{local_name}' in import from '{name.value}'",
                        item_tok.location,
                        ErrorCode.PARSE_INVALID_SYNTAX,
                    )
                seen_local.add(local_name)
                item = ImportItem(
                    name=str(item_tok.value),
                    alias=item_alias,
                    location=item_tok.location,
                )
                if item_alias is not None:
                    item._alias_location = alias_tok.location
                items.append(item)
                if not self._match(TokenType.COMMA):
                    break
                if self._check(TokenType.RPAREN):
                    break
            self._expect(TokenType.RPAREN, "Expected ')' after selective import list")
        statement = ImportStatement(
            location=location,
            module_name=name.value,
            alias=alias,
            items=items,
            exported=exported,
        )
        statement._name_location = name.location
        statement._end_line = self.tokens[self.pos - 1].location.line
        if alias is not None:
            statement._alias_location = alias_tok.location
        return statement

    def _parse_test_block(self) -> TestBlock:
        """Parse: test "name" ... end test"""
        location = self._current().location
        self._expect(TokenType.TEST)
        name_token = self._expect(TokenType.STRING, "Expected test name string")
        name = name_token.value

        body = self._parse_test_body()

        self._expect(TokenType.END, "Expected 'end' to close test block")
        self._expect(TokenType.TEST, "Expected 'test' after 'end'")

        return TestBlock(location=location, name=name, body=body)

    def _parse_test_body(self) -> list[Statement]:
        """Parse statements inside a test block, including assert statements."""
        statements: list[Statement] = []
        start = self.pos
        opener_line = self.tokens[self.pos - 1].location.line
        self._in_test_block = True
        try:
            while not self._check(TokenType.END, TokenType.EOF):
                if statements and self._current().location.line != opener_line:
                    self._reject_second_statement_on_line(start)
                start = self.pos
                statements.append(self._parse_statement())
        finally:
            self._in_test_block = False
        return statements

    def _parse_trait_def(self) -> TraitDef:
        """Parse a trait definition.

        trait TraitName
            func method_name(params) -> ReturnType
            ...
        end trait
        """
        location = self._current().location
        self._expect(TokenType.TRAIT)

        name_token = self._expect(
            TokenType.TYPE_IDENTIFIER, "Expected trait name (PascalCase)"
        )
        trait_name = name_token.value
        if self._check(TokenType.LBRACKET):
            # Reported, then skipped so the trait's methods still parse.
            self._record_error(
                ParseError(
                    f"A trait cannot take type parameters ({trait_name}[...]). "
                    "Declare the trait without them; a generic function can then "
                    f"require it, as in func f[T: {trait_name}](x: T)",
                    self._current().location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )
            )
            while not self._check(TokenType.RBRACKET, TokenType.FUNC, TokenType.EOF):
                self._advance()
            self._match(TokenType.RBRACKET)

        # Parse method signatures until 'end trait'
        methods: list[TraitMethodSig] = []
        while not (self._check(TokenType.END) or self._check(TokenType.EOF)):
            method_loc = self._current().location
            self._expect(TokenType.FUNC)
            method_name_token = self._expect(
                TokenType.IDENTIFIER, "Expected method name"
            )
            method_name = method_name_token.value

            # Parameters; an untyped `self` is `self: Self`.
            self._expect(TokenType.LPAREN)
            self._self_type = "Self"
            try:
                params = self._parse_parameter_list()
            finally:
                self._self_type = None
            self._expect(TokenType.RPAREN)

            # Return type
            self._expect(TokenType.ARROW)
            return_type = self._parse_type()

            method = TraitMethodSig(
                name=method_name,
                params=params,
                return_type=return_type,
                location=method_loc,
            )
            method._name_location = method_name_token.location
            methods.append(method)

        # Closing: end trait
        self._expect_end(TokenType.TRAIT)

        trait = TraitDef(
            location=location,
            name=trait_name,
            methods=methods,
        )
        trait._name_location = name_token.location
        return trait

    def _parse_impl_def(self) -> ImplDef:
        """Parse an impl block.

        impl TraitName for TypeName
            func method_name(params) -> ReturnType
                ...
            end func
        end impl
        """
        location = self._current().location
        self._expect(TokenType.IMPL)

        trait_name_token = self._expect(
            TokenType.TYPE_IDENTIFIER, "Expected trait name (PascalCase)"
        )
        trait_name = trait_name_token.value

        self._expect(TokenType.FOR)

        type_name_token = self._expect(
            TokenType.TYPE_IDENTIFIER, "Expected type name (PascalCase)"
        )
        target_type = type_name_token.value
        if self._check(TokenType.LBRACKET):
            self._skip_impl_type_arguments(trait_name, type_name_token)

        # Parse full function definitions until 'end impl'; an untyped
        # `self` has the implementing type.
        methods: list[FunctionDef] = []
        self._self_type = target_type
        self._self_type_location = type_name_token.location
        try:
            while not (self._check(TokenType.END) or self._check(TokenType.EOF)):
                methods.append(self._parse_function_def())
        finally:
            self._self_type = None
            self._self_type_location = None

        # Closing: end impl
        self._expect_end(TokenType.IMPL)

        impl = ImplDef(
            location=location,
            trait_name=trait_name,
            target_type=target_type,
            methods=methods,
        )
        impl._name_location = trait_name_token.location
        impl._target_location = type_name_token.location
        return impl

    def _skip_impl_type_arguments(self, trait: str, name: Token) -> None:
        """``impl Container for Queue[T]``: reported, and the rest still read."""
        opening = self.pos
        self._restore_postfix_position(opening - 1)
        self._parse_type()
        end = self._token_end(self.tokens[self.pos - 1])
        arguments = self._source_between(self.tokens[opening].location, end) or "[T]"
        method = self._peek(1)
        shown = method.value if method.type is TokenType.IDENTIFIER else "name"
        variables = [
            token.value
            for token in self.tokens[opening : self.pos]
            if token.type is TokenType.TYPE_IDENTIFIER and len(token.value) == 1
        ]
        quantified = f"[{', '.join(dict.fromkeys(variables))}]" if variables else ""
        self._record_error(
            ParseError(
                f"An impl is for a type without type arguments, so '{trait}' "
                f"cannot be implemented for {name.value}{arguments}. Write a generic "
                f"function instead, as in func {shown}{quantified}"
                f"(value: {name.value}{arguments})",
                self.tokens[opening].location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        )

    def _parse_function_def(self, is_async: bool = False) -> FunctionDef:
        """Parse a function definition."""
        location = self._current().location
        self._expect(TokenType.FUNC)

        name_token = self._expect(TokenType.IDENTIFIER, "Expected function name")
        name = name_token.value

        # Optional type parameters: func name[T, U: Ord + Hash](...)
        type_params: list[str] = []
        type_param_locations: list[SourceLocation] = []
        type_param_bounds: dict[str, list[str]] = {}
        bound_locations: dict[str, list[SourceLocation]] = {}
        if self._check(TokenType.LT):
            self._reject_angle_type_parameters(name)
        if self._match(TokenType.LBRACKET):
            while True:
                param_token = self._expect_type_parameter_name()
                param = param_token.value
                type_params.append(param)
                type_param_locations.append(param_token.location)
                if self._match(TokenType.COLON):
                    bounds = [self._expect_bound_name()]
                    while self._match(TokenType.PLUS):
                        bounds.append(self._expect_bound_name())
                    type_param_bounds[param] = [bound.value for bound in bounds]
                    bound_locations[param] = [bound.location for bound in bounds]
                if not self._match(TokenType.COMMA):
                    break
            self._expect(TokenType.RBRACKET)

        # Parameters
        self._expect(TokenType.LPAREN)
        params = self._parse_parameter_list()
        close = self._expect(TokenType.RPAREN)

        # Return type
        return_type: TypeAnnotation
        if (
            not self._check(TokenType.ARROW)
            and self._current().location.line > close.location.line
        ):
            # Reported, and the rest of the function parsed with the return
            # type left for the checker to infer: the error's fix writes it
            # (``_add_return_type_fixes``).
            after_params = SourceLocation(
                close.location.line,
                close.location.column + 1,
                close.location.filename,
            )
            error = ParseError(
                f"Function '{name}' needs a return type: write '-> Type' after "
                "its parameters, or '-> Unit' when it returns nothing",
                after_params,
                ErrorCode.PARSE_EXPECTED_TOKEN,
            )
            self._record_error(error)
            return_type = InferredType(location=after_params)
            self._missing_return_types.append((error, return_type))
        else:
            if self._check(TokenType.COLON):
                # `func f(x: Int): Int` (TypeScript, Kotlin, Python's hints).
                colon = self._current().location
                raise ParseError(
                    f"Geno writes a return type after '->', as in "
                    f"func {name}(...) -> Type",
                    colon,
                    ErrorCode.PARSE_EXPECTED_TOKEN,
                    (replace_fix(colon, ":", " ->", "Change ':' to '->'"),),
                )
            current = self._current()
            if (
                current.type is TokenType.TYPE_IDENTIFIER
                and current.location.line == close.location.line
            ):
                # `func f() Int` (Go): the return type follows '->'.
                raise ParseError(
                    f"Geno writes a return type after '->', as in "
                    f"func {name}(...) -> {current.value}",
                    current.location,
                    ErrorCode.PARSE_EXPECTED_TOKEN,
                    (insert_fix("Insert '->'", [(current.location, "-> ")]),),
                )
            self._expect(TokenType.ARROW)
            return_type = self._parse_type()

        # Optional effect annotations: with fs, io, http
        effects: list[str] = []
        effects_end: SourceLocation | None = None
        if self._match(TokenType.WITH):
            effects = self._parse_effect_list()
            effects_end = self._token_end(self.tokens[self.pos - 1])

        if self._check(TokenType.LBRACE):
            # `-> Int {` (C, JavaScript, Rust): Geno blocks have no braces.
            brace = self._current().location
            previous = self._token_end(self.tokens[self.pos - 1])
            fixes: tuple[Fix, ...] = ()
            if previous.line == brace.line and previous.column <= brace.column:
                fixes = (
                    Fix(
                        "Remove '{'",
                        (
                            TextEdit(
                                previous.line,
                                previous.column,
                                brace.line,
                                brace.column + 1,
                                "",
                            ),
                        ),
                    ),
                )
            raise ParseError(
                "Geno blocks have no braces: the body follows the signature "
                "on its own lines and ends with 'end func'",
                brace,
                ErrorCode.PARSE_INVALID_SYNTAX,
                fixes,
            )

        # Specification block
        specs = self._parse_spec_block()
        self._reject_examples_that_call(name, specs)

        # Body
        body = self._parse_statement_list()

        # Closing: end func [name]
        self._expect_end(TokenType.FUNC)
        closing = self._parse_function_closing_name(name)

        function = FunctionDef(
            location=location,
            name=name,
            params=params,
            return_type=return_type,
            specs=specs,
            body=body,
            closing_name=str(closing.value) if closing else None,
            is_async=is_async,
            effects=effects,
            type_params=type_params,
            type_param_bounds=type_param_bounds,
        )
        function._effects_end = effects_end
        function._name_location = name_token.location
        function._closing_location = closing.location if closing else None
        function._type_param_locations = tuple(type_param_locations)
        function._bound_locations = bound_locations
        return function

    def _parse_function_closing_name(self, name: str) -> Token | None:
        """Parse the optional name after ``end func``, which must be ``name``."""
        if not self._check(TokenType.IDENTIFIER) or self._at_extern_def():
            return None
        word = self._current()
        if word.value != name and word.location.line > self._peek(-1).location.line:
            return None  # The next statement, after an inner function.
        closing = self._advance()
        if closing.value != name:
            raise ParseError(
                f"Function closing name '{closing.value}' doesn't match '{name}'",
                closing.location,
                ErrorCode.PARSE_INVALID_SYNTAX,
            )
        return closing

    def _at_extern_def(self) -> bool:
        """Whether an extern declaration starts here (``extern func``).

        A declaration starts a line, so ``end func extern`` (the closing
        name of a function called ``extern``) followed by another ``func``
        is not one.
        """
        return (
            self._check(TokenType.IDENTIFIER)
            and self._current().value == "extern"
            and self._peek(1).type is TokenType.FUNC
            and (
                self.pos == 0
                or self.tokens[self.pos - 1].type in (TokenType.EXPORT, TokenType.ASYNC)
                or self._current().location.line
                > self.tokens[self.pos - 1].location.line
            )
        )

    def _parse_extern_def(
        self,
        *,
        is_async: bool = False,
        location: SourceLocation | None = None,
    ) -> FunctionDef:
        """Parse an extern function (proposal 0025)::

        [async] extern func name(params) -> Type with ffi
            python "module:function"
            js "module#export"
        end func
        """
        if location is None:
            location = self._current().location
        self._advance()  # consume 'extern'
        self._expect(TokenType.FUNC)
        name_token = self._expect(TokenType.IDENTIFIER, "Expected function name")
        name = name_token.value
        if self._check(TokenType.LBRACKET):
            raise self._error(
                f"Extern function '{name}' cannot have type parameters: a host "
                "function's argument and result types must be known"
            )
        self._expect(TokenType.LPAREN)
        params = self._parse_parameter_list()
        self._expect(TokenType.RPAREN)
        for param in params:
            if param.default_value is not None:
                raise ParseError(
                    f"Extern function '{name}' cannot give parameter "
                    f"'{param.name}' a default value",
                    param.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )
        self._expect(
            TokenType.ARROW,
            f"Extern function '{name}' needs a return type: write '-> Type' "
            "after its parameters, or '-> Unit' when it returns nothing",
        )
        return_type = self._parse_type()
        if not self._check(TokenType.WITH):
            raise self._error(
                f"Extern function '{name}' must declare 'with ffi': it runs host "
                "code, which only the 'ffi' capability allows"
            )
        self._advance()  # consume 'with'
        effects = self._parse_effect_list()
        if effects != [FFI]:
            raise self._error(
                f"Extern function '{name}' declares 'with {', '.join(effects)}'; "
                "an extern declares exactly 'with ffi', which covers whatever "
                "the host function does"
            )

        bindings: dict[str, str] = {}
        while self._check(TokenType.IDENTIFIER) and (
            self._current().value in EXTERN_TARGETS
        ):
            target = str(self._advance().value)
            if target in bindings:
                raise self._error(
                    f"Extern function '{name}' has more than one {target} binding"
                )
            spec_token = self._expect(
                TokenType.STRING,
                f"Expected the {target} binding as a string: "
                f"{target} {binding_form(target)}",
            )
            reason = binding_error(target, str(spec_token.value))
            if reason is not None:
                raise ParseError(
                    f"Invalid binding for extern function '{name}': {reason}",
                    spec_token.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                )
            bindings[target] = str(spec_token.value)
        if not self._check(TokenType.END):
            raise self._error(
                f"Expected a binding or 'end func' in extern function '{name}': "
                f'write python "module:function" or js "module#export", one '
                "per line; an extern function has no body"
            )
        if not bindings:
            raise self._error(
                f"Extern function '{name}' needs at least one binding: "
                f'python "module:function" or js "module#export"'
            )
        self._expect_end(TokenType.FUNC)
        closing = self._parse_function_closing_name(name)
        function = FunctionDef(
            location=location,
            name=name,
            params=params,
            return_type=return_type,
            specs=SpecBlock(),
            body=[],
            closing_name=str(closing.value) if closing else None,
            is_async=is_async,
            effects=effects,
            extern_bindings=bindings,
        )
        function._name_location = name_token.location
        function._closing_location = closing.location if closing else None
        return function

    def _expect_type_parameter_name(self) -> Token:
        """Consume a type parameter name, which is PascalCase like any type."""
        if self._check(TokenType.IDENTIFIER):
            name = self._current().value
            raise self._error(
                f"Type parameter '{name}' must start with an uppercase letter, "
                f"like '{name[:1].upper()}{name[1:]}'"
            )
        return self._expect(
            TokenType.TYPE_IDENTIFIER, "Expected a type parameter name such as 'T'"
        )

    def _expect_bound_name(self) -> Token:
        """Consume a bound: a built-in bound (Num, Ord, Hash) or a trait name."""
        return self._expect(
            TokenType.TYPE_IDENTIFIER,
            "Expected a bound after ':', such as 'Ord', 'Hash', 'Num' or a trait name",
        )

    def _parse_parameter_list(
        self, *, allow_inferred_types: bool = False
    ) -> list[Parameter]:
        """Parse function parameters.

        A lambda's parameters may leave out their types (``fn(x) -> x * 2``),
        which the checker infers from context; a function's may not.
        """
        params: list[Parameter] = []

        if self._check(TokenType.RPAREN):
            return params

        if (
            self._self_type is not None
            and not allow_inferred_types
            and self._check(TokenType.IDENTIFIER)
            and self._current().value == "self"
            and self._peek(1).type in (TokenType.COMMA, TokenType.RPAREN)
        ):
            # A method's receiver: `self` alone means `self: Self` in a trait
            # and `self: Circle` in `impl ... for Circle`.
            location = self._advance().location
            params.append(
                Parameter(
                    name="self",
                    param_type=SimpleType(
                        location=self._self_type_location or location,
                        name=self._self_type,
                    ),
                    location=location,
                )
            )
        else:
            params.append(self._parse_parameter(allow_inferred_types))
        while self._match(TokenType.COMMA):
            params.append(self._parse_parameter(allow_inferred_types))

        # Validate: required params must come before optional params
        seen_default = False
        for p in params:
            if p.default_value is not None:
                seen_default = True
            elif seen_default:
                self._record_error(
                    ParseError(
                        f"Required parameter '{p.name}' cannot follow a parameter with a default value",
                        p.location,
                    )
                )

        return params

    def _parse_parameter(self, allow_inferred_type: bool = False) -> Parameter:
        """Parse a single parameter: name: Type or name: Type = default"""
        location = self._current().location
        name_token = self._expect(TokenType.IDENTIFIER, "Expected parameter name")
        param_type: TypeAnnotation
        if allow_inferred_type and not self._check(TokenType.COLON):
            param_type = InferredType(location=location)
        else:
            if (
                self._check(TokenType.TYPE_IDENTIFIER)
                and self._current().location.line == name_token.location.line
            ):
                # `x Int` (Go): the name and its type are separated by ':'.
                end = self._token_end(name_token)
                raise ParseError(
                    f"Write a ':' between parameter '{name_token.value}' and its "
                    "type, as in x: Int",
                    self._current().location,
                    ErrorCode.PARSE_EXPECTED_TOKEN,
                    (insert_fix("Insert ':'", [(end, ":")]),),
                )
            self._expect(TokenType.COLON)
            self._in_lambda_params = allow_inferred_type
            try:
                param_type = self._parse_type()
            finally:
                self._in_lambda_params = False
        default_value = None
        if self._match(TokenType.ASSIGN):
            default_value = self._parse_expression()
        return Parameter(
            name=name_token.value,
            param_type=param_type,
            location=location,
            default_value=default_value,
        )

    def _reject_dotted_import(self, module: Token) -> None:
        """``import Math.*`` (Java) or ``import Math.sqrt``."""
        dot = self._current()
        member = self._peek(1)
        end = self._token_end(module)
        if member.type is TokenType.STAR:
            text = f"import {module.value}"
            edit = TextEdit(
                end.line,
                end.column,
                member.location.line,
                member.location.column + 1,
                "",
            )
        elif member.type is TokenType.IDENTIFIER:
            text = f"import {module.value} ({member.value})"
            stop = self._token_end(member)
            edit = TextEdit(
                end.line, end.column, stop.line, stop.column, f" ({member.value})"
            )
        else:
            return
        raise ParseError(
            "Geno imports a whole module, or names from it in parentheses: "
            f"write '{text}'",
            dot.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            (Fix(f"Write '{text}'", (edit,)),),
        )

    def _reject_angle_type_parameters(self, name: str) -> None:
        """``func first<T>(...)`` (Java, TypeScript, Rust): brackets, not angles."""
        less = self._current()
        index = self.pos + 1
        while index < len(self.tokens) and self.tokens[index].type in (
            TokenType.TYPE_IDENTIFIER,
            TokenType.COMMA,
            TokenType.COLON,
            TokenType.PLUS,
        ):
            index += 1
        greater = self.tokens[index] if index < len(self.tokens) else None
        fixes: tuple[Fix, ...] = ()
        if (
            greater is not None
            and greater.type is TokenType.GT
            and index > self.pos + 1
        ):
            fixes = (
                Fix(
                    "Write type parameters in brackets",
                    (
                        TextEdit(
                            less.location.line,
                            less.location.column,
                            less.location.line,
                            less.location.column + 1,
                            "[",
                        ),
                        TextEdit(
                            greater.location.line,
                            greater.location.column,
                            greater.location.line,
                            greater.location.column + 1,
                            "]",
                        ),
                    ),
                ),
            )
        raise ParseError(
            f"Geno writes type parameters in brackets, as in func {name}[T](...)",
            less.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )

    def _reject_examples_that_call(self, name: str, specs: SpecBlock) -> None:
        """Report `example f(1, 2) -> 3` in `f` (fix: `example (1, 2) -> 3`).

        An example's input is the arguments alone. Written as a call of the
        function, it would pass the call's result to the function again, and
        the example would fail with a value nobody expects.
        """
        for example in specs.examples:
            call = example.input_expr
            if not (
                isinstance(call, FunctionCall)
                and isinstance(call.function, Identifier)
                and call.function.name == name
                and call.function.location is not None
            ):
                continue
            fixes: tuple[Fix, ...] = ()
            if all(arg.name is None for arg in call.arguments):
                fixes = (
                    replace_fix(
                        call.function.location,
                        name,
                        "",
                        f"Remove '{name}' before the inputs",
                    ),
                )
            self._record_error(
                ParseError(
                    f"An example lists the inputs alone, without the function name: "
                    f"write example (...) -> output. As written, the example passes "
                    f"the result of {name}(...) to {name} again",
                    call.function.location,
                    ErrorCode.PARSE_INVALID_SYNTAX,
                    fixes,
                )
            )

    def _parse_spec_block(self) -> SpecBlock:
        """Parse specification clauses (requires, ensures, example)."""
        specs = SpecBlock()

        while True:
            if self._check(TokenType.REQUIRES):
                specs.requires.append(self._parse_requires_clause())
            elif self._check(TokenType.ENSURES):
                specs.ensures.append(self._parse_ensures_clause())
            elif self._check(TokenType.EXAMPLE):
                specs.examples.append(self._parse_example_clause())
            else:
                break

        return specs

    def _parse_requires_clause(self) -> RequiresClause:
        """Parse: requires condition"""
        location = self._current().location
        keyword = self._expect(TokenType.REQUIRES)
        condition = self._parse_expression()
        return RequiresClause(
            location=location,
            condition=condition,
            source_text=self._contract_clause_source(keyword),
        )

    def _parse_ensures_clause(self) -> EnsuresClause:
        """Parse: ensures condition"""
        location = self._current().location
        keyword = self._expect(TokenType.ENSURES)
        condition = self._parse_expression()
        return EnsuresClause(
            location=location,
            condition=condition,
            source_text=self._contract_clause_source(keyword),
        )

    def _parse_example_clause(self) -> ExampleClause:
        """Parse: example input -> output or example input1, input2, ... -> output"""
        location = self._current().location
        self._expect(TokenType.EXAMPLE)

        # Parse comma-separated input expressions until we hit ARROW.
        # `example -> output` is the zero-argument form, equivalent to
        # `example () -> output`: a nullary function has no input to write, and
        # examples are mandatory, so accept the bare arrow as well.
        inputs: list[Expression] = []
        first_input = self.pos
        if not self._check(TokenType.ARROW):
            inputs.append(self._parse_expression())
            while self._match(TokenType.COMMA):
                inputs.append(self._parse_expression())

        # If there's only one input, use it directly; otherwise wrap in tuple
        if len(inputs) == 1:
            input_expr = inputs[0]
        else:
            input_expr = TupleExpr(location=location, elements=inputs)

        if inputs and self._at_panics_word():
            return self._parse_panics_tail(location, input_expr)
        if self._is_single_word(inputs, first_input, "panics") and (
            self._ends_zero_input_panics()
        ):
            return self._recover_zero_input_panics(location)

        arrow = self._expect(TokenType.ARROW)
        inputs_end = self._code_end_before(arrow, self.tokens[self.pos - 2])
        expectation = self._current()
        first_output = self.pos
        output_expr = self._parse_expression()
        last = self.tokens[self.pos - 1]
        message: str | None = None
        following = self._current()
        if (
            self._is_single_word([output_expr], first_output, "panics")
            and following.type is TokenType.STRING
            and following.location.line == last.location.line
        ):
            # `-> panics "m"`: a value example cannot carry a message, so the
            # string belongs to the expectation (and the checker reports
            # E330 with a fix to the `panics` form), not to the body.
            last = self._advance()
            message = last.value

        return ExampleClause(
            location=location,
            input_expr=input_expr,
            output_expr=output_expr,
            panic_message=message,
            arrow_location=arrow.location,
            expectation_location=expectation.location,
            end_location=last.location,
            inputs_end_location=inputs_end,
        )

    def _is_single_word(
        self, expressions: list[Expression], start: int, word: str
    ) -> bool:
        """``expressions`` is the identifier ``word`` alone, one token from ``start``."""
        return (
            len(expressions) == 1
            and isinstance(expressions[0], Identifier)
            and expressions[0].name == word
            and self.pos == start + 1
        )

    def _code_end_before(self, token: Token, previous: Token) -> SourceLocation | None:
        """Just after the code before ``token`` on its line.

        ``None`` when ``previous`` (the token before it) is on an earlier line,
        or the source text is unknown.
        """
        location = token.location
        if (
            self._source_lines is None
            or previous.location.line != location.line
            or not 0 < location.line <= len(self._source_lines)
        ):
            return None
        before = self._source_lines[location.line - 1][: location.column - 1]
        before = before.rstrip()
        if not before:
            return None
        return SourceLocation(location.line, len(before) + 1, location.filename)

    def _ends_zero_input_panics(self) -> bool:
        """After an input ``panics``: the end of the line, or a message string.

        That is `example panics` or `example panics "m"`, a zero-argument
        panics example missing its `()` (0.6 reported "Expected '->'" here).
        """
        current = self._current()
        previous = self.tokens[self.pos - 1]
        if current.type is TokenType.ARROW:
            return False  # `example panics` / `-> 1` on the next line
        return (
            current.type is TokenType.EOF
            or current.location.line > previous.location.line
            or current.type is TokenType.STRING
        )

    def _recover_zero_input_panics(self, location: SourceLocation) -> ExampleClause:
        """Report `example panics` (E201, fix: `example () panics`) and go on."""
        panics = self.tokens[self.pos - 1]
        self._record_error(
            ParseError(
                "A zero-argument panics example is written `example () panics`",
                panics.location,
                ErrorCode.PARSE_EXPECTED_TOKEN,
                (insert_fix("Write 'example () panics'", [(panics.location, "() ")]),),
            )
        )
        return self._finish_panics_example(
            location, TupleExpr(location=panics.location, elements=[]), panics
        )

    def _at_panics_word(self) -> bool:
        """The current token is the contextual word ``panics`` after inputs.

        ``panics`` stays an ordinary identifier: it means "expects a panic"
        only directly after an example's inputs, with no arrow, on the line of
        the last input token. Anywhere else 0.6 reported "Expected '->'".
        """
        current = self._current()
        return (
            current.type is TokenType.IDENTIFIER
            and current.value == "panics"
            and current.location.line == self.tokens[self.pos - 1].location.line
        )

    def _parse_panics_tail(
        self, location: SourceLocation, input_expr: Expression
    ) -> ExampleClause:
        """Parse ``panics`` and its optional same-line message string."""
        return self._finish_panics_example(location, input_expr, self._advance())

    def _finish_panics_example(
        self, location: SourceLocation, input_expr: Expression, panics: Token
    ) -> ExampleClause:
        """Parse the optional message after the (consumed) word ``panics``."""
        last = panics
        message: str | None = None
        following = self._current()
        same_line = following.location.line == last.location.line
        if same_line and following.type is TokenType.STRING:
            last = self._advance()
            message = last.value
            following = self._current()
            same_line = following.location.line == last.location.line
        if same_line and following.type is not TokenType.EOF:
            # Without this, `example 1 panics f"x"` would quietly parse the
            # f-string as the function's first statement.
            raise ParseError(
                "Expected a message string or the end of the line after 'panics'",
                following.location,
                ErrorCode.PARSE_EXPECTED_TOKEN,
            )
        if message == "":
            self._record_error(self._empty_panic_message(panics, last))
            message = None
        return ExampleClause(
            location=location,
            input_expr=input_expr,
            output_expr=None,
            panic_message=message,
            expectation_location=panics.location,
            end_location=last.location,
        )

    def _empty_panic_message(self, panics: Token, message: Token) -> ParseError:
        """E202 for `panics ""`, with a fix that deletes the string."""
        start = panics.location
        end = self._token_source_end(message)
        fixes: tuple[Fix, ...] = ()
        if end is not None and end.line == start.line:
            fixes = (
                Fix(
                    "Remove the empty message",
                    (
                        TextEdit(
                            start.line,
                            start.column + len("panics"),
                            end.line,
                            end.column,
                            "",
                        ),
                    ),
                ),
            )
        return ParseError(
            "An empty panics message matches every panic; omit it",
            message.location,
            ErrorCode.PARSE_INVALID_SYNTAX,
            fixes,
        )


# =============================================================================
# Convenience Functions
# =============================================================================


def parse(source: str, filename: str = "<stdin>") -> Program:
    """
    Parse Geno source code into an AST.

    Args:
        source: Source code string
        filename: Filename for error messages

    Returns:
        Program AST node

    Raises:
        ParseError: If the source code is invalid
    """
    from .lexer import Lexer

    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()
    parser = Parser(tokens, source)
    return parser.parse_program()


def parse_expression(source: str, filename: str = "<expression>") -> Expression:
    """
    Parse one Geno expression, such as an example's inputs.

    Args:
        source: The expression's source text
        filename: Filename for error messages

    Returns:
        The expression's AST

    Raises:
        ParseError: If the text is not exactly one expression
    """
    from .lexer import Lexer

    tokens = Lexer(source, filename).tokenize()
    parser = Parser(tokens, source)
    expression = parser._parse_expression()
    while parser._match(TokenType.NEWLINE):
        pass
    if not parser._check(TokenType.EOF):
        token = parser._current()
        raise ParseError(
            f"Expected the end of the expression, got {token_type_to_str(token.type)}",
            token.location,
        )
    return expression
