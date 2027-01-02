"""Warnings that need the types of a program that checks.

Each names code that the type checker accepts and that does something other
than it seems to, without an error at run time:

- **W304**: a line whose value is dropped and that does nothing else, as in
  ``xs.append(4)``, which returns a new list and leaves ``xs`` as it was;
- **W305**: a call whose ``Result`` is dropped, with the error it may hold;
- **W306**: an async call that nothing awaits, so that it may never run;
- **W307**: ``Int / Int`` whose whole result is then used as a Float, as in
  ``return xs.sum() / xs.length()`` from a function that returns a Float;
- **W308**: a ``match`` arm that never runs, because the arms before it take
  every value it is for, as after ``| red ->``, a variable and not ``Red``;
- **W309**: a regular expression in the source that the runtime never accepts;
- **W310**: a typed hole, ``?todo: Int``, which stops the program there.

The type checker leaves the types on the tree, with what the lints need from a
scope: ``ExpressionStatement._unused`` and ``_unreachable_arms`` of a match. So
the lints read the tree once it is checked, next to those of ``source_lints``.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from .ast_nodes import (
    FORMAT_OPERATOR,
    AssignStatement,
    AwaitExpr,
    BinaryOp,
    BooleanLiteral,
    ConstructorCall,
    ExampleClause,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FloatLiteral,
    FStringExpr,
    FunctionCall,
    FunctionDef,
    Identifier,
    ImplDef,
    IndexAccess,
    IntegerLiteral,
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListLiteral,
    MapLiteral,
    MatchArm,
    MatchExpr,
    MatchStatement,
    ModuleConstant,
    Pipeline,
    PipelineStage,
    Program,
    PropagateExpr,
    ReturnStatement,
    SimpleType,
    Statement,
    StringLiteral,
    TestBlock,
    TupleExpr,
    TypeAnnotation,
    TypeDef,
    TypedHole,
    TypeIdentifier,
    UnaryOp,
    UnreachableArm,
    VariablePattern,
    VarStatement,
    WildcardPattern,
    WithExpr,
    _public_ast_field_names,
)
from .diagnostics import Diagnostic, ErrorCode, Fix, Severity, TextEdit, insert_fix
from .lexer import string_literal_end
from .tokens import SourceLocation
from .types import (
    AsyncType,
    BoolType,
    FloatType,
    FuncType,
    IntType,
    ListType,
    OptionType,
    ResultType,
    StringType,
    TupleType,
    Type,
    UnitType,
)

if TYPE_CHECKING:
    from .symbol_table import SymbolTable

_LEAF_TYPES: frozenset[type] = frozenset(
    {str, int, float, bool, bytes, type(None), SourceLocation}
)

# Effects of builtins that only read: dropping what they return drops all of it.
_READING_EFFECTS = frozenset({"clock", "env", "regex"})

# Builtins called to stop the program when there is no value to take.
_CHECKING_BUILTINS = frozenset(
    {"unwrap", "option_expect", "result_expect", "result_unwrap"}
)

# Operators that give a Float when one side is a Float and the other an Int, and
# those that compare the two.
_WIDENING_OPERATORS = frozenset(
    {"+", "-", "*", "/", "%", "**", "==", "!=", "<", ">", "<=", ">="}
)

# Builtins over any number: with a Float among the arguments, all are Floats.
_NUMBER_BUILTINS = frozenset({"add", "clamp", "max", "min", "multiply", "subtract"})

_SCALAR_TYPES = (IntType, FloatType, BoolType, StringType)

_ROUNDING_DOWN = frozenset({"floor", "math_floor"})

_PATTERN_BUILTINS = frozenset({"regex_find_all", "regex_match", "regex_replace"})

# These do nothing but make their own value, whatever their operands do.
_PLAIN_EXPRESSIONS: frozenset[type] = frozenset(
    {
        BooleanLiteral,
        ConstructorCall,
        FieldAccess,
        FloatLiteral,
        Identifier,
        IndexAccess,
        IntegerLiteral,
        LambdaExpr,
        StringLiteral,
        TypeIdentifier,
        UnaryOp,
        WithExpr,
    }
)

# These only collect what their parts return, so a part may be the point.
_COLLECTING_EXPRESSIONS: frozenset[type] = frozenset(
    {FStringExpr, ListComprehension, ListLiteral, MapLiteral, TupleExpr}
)

_IGNORE_ON_PURPOSE = "To drop it on purpose, write let _ignored = ..."


def place_root(place: Expression) -> str | None:
    """The variable a chain of field reads starts from: ``a`` in ``a.b.c``."""
    while isinstance(place, FieldAccess):
        place = place.target
    return place.name if isinstance(place, Identifier) else None


def _place_text(place: Expression) -> str:
    if isinstance(place, FieldAccess):
        return f"{_place_text(place.target)}.{place.field_name}"
    assert isinstance(place, Identifier)
    return place.name


def updated_place(
    expression: Expression, value_type: Type
) -> tuple[Expression | None, Type]:
    """The variable or field that *expression* looks meant to change, and the
    type of the value it would get.

    That is where a chain of calls starts (``xs`` in ``xs.sort().take(3)``, in
    ``append(xs, 1)`` and in ``p with (x: 1)``), or the left side of an ``==``
    written for an ``=``. A free call says nothing about a number or a text it
    only takes as an argument, as in ``max(a, b)`` or ``greet(name)``.
    """
    if isinstance(expression, BinaryOp):
        left, right = expression.left, expression.right
        if expression.operator != "==" or place_root(left) is None:
            return None, value_type
        return left, right._resolved_type or value_type
    node = expression
    while True:
        if isinstance(node, FunctionCall):
            if not node.arguments:
                return None, value_type
            first = node.arguments[0]
            if node._method_call is None and (
                first.name is not None
                or isinstance(
                    value_type,
                    _SCALAR_TYPES[:3] if node._resolved_builtin_name else _SCALAR_TYPES,
                )
            ):
                return None, value_type
            node = first.value
        elif isinstance(node, WithExpr):
            node = node.target
        elif isinstance(node, Pipeline):
            node = node.initial
        elif node is not expression and place_root(node) is not None:
            return node, value_type
        else:
            return None, value_type


def _runs_effects(
    function_type: Any, arguments: list[Expression], builtin: Any
) -> bool:
    """Whether a call may do something besides returning its value."""
    if not isinstance(function_type, FuncType) or function_type.effect_polymorphic:
        return True
    effects = function_type.effects
    if effects and not (builtin and effects <= _READING_EFFECTS):
        return True
    # A function passed on, as in `xs.map(show)`, may be called.
    return any(
        isinstance(argument._resolved_type, FuncType)
        and argument._resolved_type.effects
        for argument in arguments
    )


def _call_has_effects(call: FunctionCall) -> bool:
    return _runs_effects(
        call.function._resolved_type,
        [argument.value for argument in call.arguments],
        call._resolved_builtin_name,
    )


def _stage_has_effects(stage: PipelineStage) -> bool:
    if stage._call is not None:
        return _call_has_effects(stage._call)
    return _runs_effects(
        stage._trait_method_type or stage.function._resolved_type,
        stage.arguments,
        stage.function._resolved_builtin_name,
    )


def _has_effects(expression: Expression) -> bool:
    """Whether evaluating *expression* may do more than return its value."""
    for node in _nodes([expression]):
        ntype = type(node)
        if ntype is FunctionCall:
            if _call_has_effects(node):
                return True
        elif ntype is PipelineStage:
            if _stage_has_effects(node):
                return True
        elif ntype is PropagateExpr:
            return True
    return False


def _only_returns(expression: Expression) -> bool:
    """Whether a line with *expression* alone does nothing the program sees."""
    if isinstance(expression, FunctionCall):
        return expression._resolved_builtin_name not in _CHECKING_BUILTINS and (
            not _call_has_effects(expression)
        )
    if isinstance(expression, Pipeline):
        stage = expression.stages[-1]
        return (
            stage.function._resolved_builtin_name not in _CHECKING_BUILTINS
            and not _stage_has_effects(stage)
        )
    if isinstance(expression, BinaryOp):
        # `ok and save(x)` runs its right side only sometimes, on purpose.
        return expression.operator not in ("and", "or") or not _has_effects(
            expression.right
        )
    if type(expression) in _COLLECTING_EXPRESSIONS:
        return not _has_effects(expression)
    return type(expression) in _PLAIN_EXPRESSIONS


def _nodes(roots: list[Any]) -> Iterator[Any]:
    """Every node under *roots*, without examples and type annotations."""
    stack = list(reversed(roots))
    while stack:
        node = stack.pop()
        ntype = type(node)
        if ntype in _LEAF_TYPES:
            continue
        if ntype is list or ntype is tuple:
            stack.extend(reversed(node))
            continue
        if ntype is ExampleClause or isinstance(node, TypeAnnotation):
            continue
        yield node
        for name in reversed(_public_ast_field_names(ntype)):
            value = getattr(node, name)
            if type(value) not in _LEAF_TYPES:
                stack.append(value)


class _SourceText:
    """Positions in the text of a module, for the edits of a fix."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._starts = [0]
        for line in text.split("\n"):
            self._starts.append(self._starts[-1] + len(line) + 1)

    def offset(self, location: SourceLocation) -> int:
        line = min(max(location.line, 1), len(self._starts) - 1)
        return self._starts[line - 1] + location.column - 1

    def edit(self, start: int, end: int, text: str) -> TextEdit:
        first = bisect_right(self._starts, start)
        last = bisect_right(self._starts, end)
        return TextEdit(
            first,
            start - self._starts[first - 1] + 1,
            last,
            end - self._starts[last - 1] + 1,
            text,
        )

    def line_from(self, location: SourceLocation) -> str | None:
        """The rest of the line, if it is short and closes what it opens."""
        start = self.offset(location)
        end = self.text.find("\n", start)
        line = self.text[start : end if end != -1 else None].rstrip()
        depth = 0
        index = 0
        while index < len(line):
            char = line[index]
            if char == '"':
                index = string_literal_end(line, index)
                continue
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
                if depth < 0:
                    return None
            elif line.startswith(("//", "/*"), index):
                return None
            index += 1
        return line if depth == 0 and 0 < len(line) <= 60 else None

    def close_of(self, start: int) -> int | None:
        """Just past the bracket that closes the one at *start*."""
        text = self.text
        depth = 0
        index = start
        while index < len(text):
            char = text[index]
            if char == '"':
                index = self._string_end(index)
                continue
            if text.startswith(("//", "/*"), index):
                return None  # a comment may hold a bracket
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        return None

    def _string_end(self, start: int) -> int:
        if not self.text.startswith('"""', start):
            return string_literal_end(self.text, start)
        end = self.text.find('"""', start + 3)
        return len(self.text) if end == -1 else end + 3

    def call_end(self, location: SourceLocation) -> int | None:
        """Just past the call that starts at *location*, as ``a.b(c).d(e)``."""
        text = self.text
        index = self.offset(location)
        end = None
        while index < len(text):
            char = text[index]
            if char in "([":
                close = self.close_of(index)
                if close is None:
                    return None
                end = index = close
            elif char == '"':
                index = self._string_end(index)
            elif char.isalnum() or char in "_.":
                index += 1
            else:
                # A chain may go on, on the next line.
                after = index
                while after < len(text) and text[after] in " \t\r\n":
                    after += 1
                if after == index or after == len(text) or text[after] != ".":
                    break
                index = after
        return end if end == index and text[end - 1] == ")" else None

    def operator_before(self, location: SourceLocation, operator: str) -> int | None:
        """Where the *operator* is whose right operand starts at *location*."""
        index = self.offset(location)
        while index > 0 and self.text[index - 1] in " \t\r\n(":
            index -= 1
        start = index - len(operator)
        return start if start > 0 and self.text[start:index] == operator else None

    def operand_before(
        self, location: SourceLocation, operator: int, signs: int
    ) -> tuple[int, int] | None:
        """The operand from *location* up to *operator*, with its parentheses.

        A location is past the parentheses and the *signs* (``-``) that an
        operand starts with.
        """
        text = self.text
        end = operator
        while end > 0 and text[end - 1] in " \t\r\n":
            end -= 1
        start = index = self.offset(location)
        outer = 0  # parentheses that close in the operand and open before it
        while index < end:
            char = text[index]
            if char in "([{":
                close = self.close_of(index)
                if close is None or close > end:
                    return None
                index = close
                continue
            if char == '"':
                index = self._string_end(index)
                continue
            if text.startswith(("//", "/*"), index):
                return None
            outer += char == ")"
            index += 1
        while outer or signs:
            start -= 1
            while start > 0 and text[start] in " \t\r\n":
                start -= 1
            if start >= 0 and outer and text[start] == "(":
                outer -= 1
            elif start >= 0 and signs and text[start] in "-~":
                signs -= 1
            else:
                return None
        return (start, end) if start < end else None

    def stands_alone(self, start: int, end: int) -> bool:
        """Whether no operator or call is next to the text from start to end."""
        line = self.text.rfind("\n", 0, start) + 1
        return bool(
            _BEFORE_VALUE.search(self.text, line, start)
            and _AFTER_VALUE.match(self.text, end)
        )


class _Body:
    """A list of statements or expressions that is walked on its own."""

    __slots__ = ("awaits", "in_test", "last_of_lambda", "nodes", "wants_unit")

    def __init__(
        self, nodes: list[Any], *, in_test: bool = False, awaits: bool = False
    ) -> None:
        self.nodes = nodes
        self.awaits = awaits  # `await` is allowed here
        self.in_test = in_test
        self.last_of_lambda: Statement | None = None
        self.wants_unit = False


class _Linter:
    def __init__(self, program: Program, source: str | None) -> None:
        self._program = program
        self._source = source
        self._source_text: _SourceText | None = None
        self._definition: Any = None  # the one being walked
        self._bodies: list[_Body] = []
        # The last statement of each block, by id.
        self._block_ends: set[int] = set()
        self._symbols: SymbolTable | None = None
        # The arguments of `floor`, by id.
        self._whole: set[int] = set()
        # Names bound to an async call, which is lost if nothing reads the name.
        self._async_bindings: list[tuple[LetStatement | VarStatement, _Body]] = []
        # By location, as the body of an or-pattern arm is in the tree once per
        # alternative.
        self._found: dict[tuple[ErrorCode, SourceLocation], Diagnostic] = {}

    def run(self) -> list[Diagnostic]:
        for defn in self._program.definitions:
            self._definition = defn
            if isinstance(defn, FunctionDef):
                self._function(defn)
            elif isinstance(defn, ImplDef):
                for method in defn.methods:
                    self._function(method)
            elif isinstance(defn, TestBlock):
                self._bodies.append(_Body(defn.body, in_test=True))
            elif isinstance(defn, ModuleConstant):
                self._bodies.append(_Body([defn.value]))
            elif isinstance(defn, TypeDef):
                for variant in defn.variants:
                    if variant.field_defaults:
                        defaults = list(variant.field_defaults.values())
                        self._bodies.append(_Body(defaults))
            while self._bodies:
                self._walk(self._bodies.pop())
            if self._async_bindings:
                self._unread_async_bindings(defn)
        return sorted(
            self._found.values(),
            key=lambda d: (
                (d.location.line, d.location.column) if d.location else (0, 0)
            ),
        )

    def _function(self, defn: FunctionDef) -> None:
        contracts = [c.condition for c in defn.specs.requires]
        contracts.extend(c.condition for c in defn.specs.ensures)
        defaults = [p.default_value for p in defn.params if p.default_value is not None]
        if contracts or defaults:
            self._bodies.append(_Body([*contracts, *defaults]))
        awaits = defn.is_async or defn.name == "main"
        self._bodies.append(_Body(defn.body, awaits=awaits))

    def _walk(self, body: _Body) -> None:
        handlers = _HANDLERS
        leaves = _LEAF_TYPES
        stack = list(reversed(body.nodes))
        if stack:
            self._block_ends.add(id(body.nodes[-1]))
        while stack:
            node = stack.pop()
            ntype = type(node)
            if ntype in leaves:
                continue
            if ntype is list:
                if node and isinstance(node[-1], ExpressionStatement):
                    self._block_ends.add(id(node[-1]))
                stack.extend(reversed(node))
                continue
            if ntype is tuple:
                stack.extend(reversed(node))
                continue
            handler = handlers.get(ntype)
            if handler is not None:
                handler(self, node, body)
                if ntype is LambdaExpr:
                    continue  # its body is walked on its own
            elif isinstance(node, TypeAnnotation):
                continue
            for name in reversed(_public_ast_field_names(ntype)):
                value = getattr(node, name)
                if type(value) not in leaves:
                    stack.append(value)

    def _text(self) -> _SourceText | None:
        if self._source_text is None and self._source is not None:
            self._source_text = _SourceText(self._source)
        return self._source_text

    def _warn(
        self,
        code: ErrorCode,
        message: str,
        location: SourceLocation,
        fixes: tuple[Fix, ...] = (),
    ) -> None:
        self._found.setdefault(
            (code, location),
            Diagnostic(
                code=code,
                message=message,
                severity=Severity.WARNING,
                location=location,
                fixes=fixes,
            ),
        )

    # -- Handlers, by the type of the node -----------------------------------

    def _binary_op(self, node: BinaryOp, body: _Body) -> None:
        operator = node.operator
        if operator in _WIDENING_OPERATORS:
            left, right = node.left, node.right
            left_type, right_type = (
                type(left._resolved_type),
                type(right._resolved_type),
            )
            if left_type is right_type:
                if node._float_promotion == "F" and id(node) not in self._whole:
                    self._widened(node)
            elif left_type is IntType and right_type is FloatType:
                self._widened(left)
            elif left_type is FloatType and right_type is IntType:
                self._widened(right)
        elif operator == FORMAT_OPERATOR and node._resolved_builtin_name == "float":
            # `{a / b:.1f}`: the spec writes an Int as a Float.
            if type(node.left._resolved_type) is IntType:
                self._widened(node.left)

    def _negation(self, node: UnaryOp, body: _Body) -> None:
        if node._float_promotion == "F":
            self._widened(node)

    def _call(self, node: FunctionCall, body: _Body) -> None:
        builtin = node._resolved_builtin_name
        if builtin in _ROUNDING_DOWN or _call_name(node) == "Math.floor":
            # `floor(n / 2)` asks for the whole number that `/` gives.
            self._whole.update(id(argument.value) for argument in node.arguments)
        elif builtin == "int_to_float":
            if node.arguments:
                self._widened(node.arguments[0].value, node)
        elif builtin in _NUMBER_BUILTINS and type(node._resolved_type) is FloatType:
            for argument in node.arguments:
                if type(argument.value._resolved_type) is IntType:
                    self._widened(argument.value)
        elif builtin in _PATTERN_BUILTINS:
            self._regex(node)

    def _regex(self, call: FunctionCall) -> None:
        """Ask the runtime's own validator about a pattern the source holds."""
        pattern = next(
            (
                argument.value
                for position, argument in enumerate(call.arguments)
                if argument.name == "pattern"
                or (argument.name is None and not position)
            ),
            None,
        )
        if isinstance(pattern, Identifier):
            pattern = self._constant_value(pattern)
        if not isinstance(pattern, StringLiteral):
            return
        problem = _pattern_problem(pattern.value, str(call._resolved_builtin_name))
        if problem is not None:
            self._warn(
                ErrorCode.WARN_REFUSED_PATTERN,
                f"This pattern stops the program when it is used: {problem}",
                pattern.location,
            )

    def _declared_at(self, name: Identifier) -> SourceLocation | None:
        """The declaration that *name* reads where it stands, when known."""
        if self._symbols is None:
            from .symbol_table import build_symbol_table

            self._symbols = build_symbol_table(self._program)
        at = name.location
        found = self._symbols.ref_at(at.filename, at.line, at.column)
        if found is None or found.name != name.name:
            return None
        return found.definition.location

    def _constant_value(self, name: Identifier) -> Expression | None:
        """What *name* always stands for: the value of a ``let`` or constant."""
        declared = self._declared_at(name)
        if declared is None:
            return None
        for node in _nodes([self._definition, *self._program.definitions]):
            if (
                isinstance(node, (LetStatement, ModuleConstant))
                and node.name == name.name
                and node.location == declared
            ):
                return node.value
        return None

    def _hole(self, node: TypedHole, body: _Body) -> None:
        self._warn(
            ErrorCode.WARN_UNFILLED_HOLE,
            f"The typed hole '?{node.name}' is not filled in: the program stops when "
            f"it gets here. Write a value of type {node._resolved_type} in its place",
            node.location,
        )

    def _pipeline(self, node: Pipeline, body: _Body) -> None:
        first = node.stages[0]
        builtin = first.function._resolved_builtin_name
        if builtin in _ROUNDING_DOWN:
            return
        converts = builtin == "int_to_float"
        if converts or first._piped_promotions.get(0) == "F":
            self._widened(node.initial, fixable=not converts)

    def _widened(
        self,
        value: Expression,
        conversion: FunctionCall | None = None,
        *,
        fixable: bool = True,
    ) -> None:
        """Warn about each ``/`` of two Ints in *value*, an Int used as a Float.

        Only through arithmetic on the quotient: any other use of it, a name or
        a ``%`` included, takes the whole number on purpose, and so does
        rounding down to a multiple, ``n / 10 * 10``. *conversion* is the
        ``int_to_float`` call that *value* is given to.
        """
        pending = [value]
        while pending:
            node = pending.pop()
            if isinstance(node, UnaryOp):
                pending.append(node.operand)
            elif isinstance(node, MatchExpr):
                fixable = fixable and conversion is None
                pending.extend(
                    arm.body[0].value
                    for arm in node.arms
                    if arm.body and isinstance(arm.body[0], ReturnStatement)
                )
            elif not isinstance(node, BinaryOp):
                continue
            elif node.operator == "/":
                while isinstance(node.left, BinaryOp) and node.left.operator == "/":
                    node = node.left
                left, right = node.left, node.right
                if not (
                    isinstance(left, IntegerLiteral)
                    and isinstance(right, IntegerLiteral)
                    and right.value != 0
                    and left.value % right.value == 0
                ):
                    self._int_division(node, conversion, fixable)
            elif node.operator in ("+", "-") or (
                node.operator == "*" and not _rounds_down(node)
            ):
                pending += (node.left, node.right)
            elif node.operator == "**":
                pending.append(node.left)

    def _int_division(
        self, division: BinaryOp, conversion: FunctionCall | None, fixable: bool
    ) -> None:
        converted = "a.to_float() / b"
        fixes: tuple[Fix, ...] = ()
        text = self._text() if fixable else None
        if text is not None:
            found = _float_division_fix(text, division, conversion)
            if found is not None:
                left, fix = found
                fixes = (fix,)
                if len(left) <= 40 and "\n" not in left:
                    converted = left
        self._warn(
            ErrorCode.WARN_INT_DIVISION,
            "'/' between two Ints drops the fraction, as 1 / 2 is 0, and the result "
            "is then used as a Float. To keep the fraction, make one side a Float, as "
            f"in {converted}. To round down on purpose, name the Int first: "
            "let whole = ...",
            division.location,
            fixes,
        )

    def _lambda(self, node: LambdaExpr, body: _Body) -> None:
        if node.block_body is None:
            self._bodies.append(_Body([node.body], in_test=body.in_test))
            return
        inner = _Body(node.block_body, in_test=body.in_test)
        if node.block_body:
            inner.last_of_lambda = node.block_body[-1]
        declared, expected = node.return_type, node._context_type
        inner.wants_unit = (
            isinstance(expected, FuncType)
            and isinstance(expected.return_type, UnitType)
        ) or (isinstance(declared, SimpleType) and declared.name == "Unit")
        self._bodies.append(inner)

    def _expression_statement(self, stmt: ExpressionStatement, body: _Body) -> None:
        facts = stmt._unused
        if facts is None:
            return
        expr = stmt.expression
        value_type = expr._resolved_type
        ends_lambda = stmt is body.last_of_lambda and not body.wants_unit
        # As the last line of its block, a value may be a forgotten `return`.
        returnable = facts.returnable and id(stmt) in self._block_ends
        if type(expr) is StringLiteral and not (ends_lambda or returnable):
            return  # a note, as a Python docstring
        if isinstance(value_type, ListType) and isinstance(
            value_type.element_type, UnitType
        ):
            return  # `xs.map(fn(x) do ... end fn)`: there is no value to lose
        if _holds_async(value_type):
            self._not_awaited(stmt, body.awaits, ends_lambda)
            return
        if isinstance(value_type, ResultType) and isinstance(
            expr, (FunctionCall, Pipeline, AwaitExpr)
        ):
            self._unused_result(stmt, ends_lambda, returnable)
            return
        if not _only_returns(expr):
            return
        message, fixes = self._unused_value(stmt, ends_lambda, returnable, body.in_test)
        self._warn(ErrorCode.WARN_UNUSED_VALUE, message, stmt.location, fixes)

    def _match(self, node: MatchStatement | MatchExpr, body: _Body) -> None:
        if node._from_if_let if isinstance(node, MatchStatement) else node.from_if_let:
            self._if_let(node)
            return
        default_named = False
        for index, note in enumerate(node._unreachable_arms):
            cover = note.covered_by
            if not note.misread:
                subject, verb = "This arm", "never runs"
                if note.alternative:
                    subject = "This alternative"
                if cover is None:
                    why = "the arms before it take every value it matches"
                elif isinstance(cover.pattern, (VariablePattern, WildcardPattern)):
                    if default_named:
                        continue  # said of the first arm after it
                    default_named = True
                    if index + 1 < len(node._unreachable_arms):
                        subject, verb = "This arm and those after it", "never run"
                    why = f"the arm at line {cover.location.line} takes every value"
                else:
                    why = (
                        f"the arm at line {cover.location.line} takes every value it "
                        "matches"
                    )
                self._warn(
                    ErrorCode.WARN_UNREACHABLE_ARM,
                    f"{subject} {verb}: {why}",
                    note.location,
                )
                continue
            assert cover is not None
            variable, constructor = note.misread[0]
            message = (
                f"'{variable.name}' is a new variable here and takes any value, so "
                f"the arm at line {note.location.line} never runs. "
            )
            if constructor is not None:
                message += f"To match the constructor, write {constructor}"
                used = _misread_name_in_use(node, note)
                if used is None:
                    fixes = _constructor_fix(note)
                else:
                    message += f". Its arm uses '{used}', so that has to change too"
                    fixes = ()
            else:
                message += (
                    f"To compare with the '{variable.name}' defined before the "
                    f"match, write | value when value == {variable.name}"
                )
                fixes = _comparison_fix(node, cover, variable)
            self._warn(
                ErrorCode.WARN_UNREACHABLE_ARM, message, variable.location, fixes
            )

    def _if_let(self, node: MatchStatement | MatchExpr) -> None:
        """``if let x = option then``, which is always true."""
        pattern = node.arms[0].pattern
        type_ = node.scrutinee._resolved_type
        if not isinstance(pattern, VariablePattern):
            return
        if not isinstance(type_, (OptionType, ResultType)):
            return
        wanted = "Some" if isinstance(type_, OptionType) else "Ok"
        other = "None" if isinstance(type_, OptionType) else "an Err"
        self._warn(
            ErrorCode.WARN_UNREACHABLE_ARM,
            f"'{pattern.name}' takes any value, {other} too, so this 'if let' is "
            f"always true. To take the value out, write {wanted}({pattern.name})",
            pattern.location,
        )

    def _not_awaited(
        self, stmt: ExpressionStatement, awaits: bool, ends_lambda: bool
    ) -> None:
        expr = stmt.expression
        message = "Nothing awaits this async call, so it may never run. "
        fixes: tuple[Fix, ...] = ()
        if ends_lambda:
            message += "To give it back from the lambda, write return in front of it"
            fixes = _return_fix(stmt)
        elif awaits and isinstance(expr._resolved_type, AsyncType):
            message += "Write await in front of it"
            if isinstance(expr, FunctionCall):
                fixes = (insert_fix("Add 'await'", [(stmt.location, "await ")]),)
        elif awaits:
            message += "Name the value and await each call in it"
        else:
            message += (
                "Only an async function and main can await: make this function "
                "async and write await in front of the call"
            )
        self._warn(ErrorCode.WARN_NOT_AWAITED, message, stmt.location, fixes)

    def _async_binding(self, stmt: LetStatement | VarStatement, body: _Body) -> None:
        if not stmt.name.startswith("_") and _holds_async(stmt.value._resolved_type):
            self._async_bindings.append((stmt, body))

    def _unread_async_bindings(self, defn: Any) -> None:
        bindings, self._async_bindings = self._async_bindings, []
        names = {stmt.name for stmt, _body in bindings}
        # None stands for a read whose declaration is not known.
        read = {
            (node.name, self._declared_at(node))
            for node in _nodes([defn])
            if type(node) is Identifier and node.name in names
        }
        for stmt, body in bindings:
            if not read.isdisjoint([(stmt.name, stmt.location), (stmt.name, None)]):
                continue
            message = (
                f"Nothing reads '{stmt.name}', so nothing awaits its async call and "
                "it may never run. "
            )
            fixes: tuple[Fix, ...] = ()
            value = stmt.value
            if body.awaits and isinstance(value._resolved_type, AsyncType):
                message += "Write await in front of the call"
                if isinstance(value, FunctionCall) and stmt.type_annotation is None:
                    fixes = (insert_fix("Add 'await'", [(value.location, "await ")]),)
            else:
                message += "Await it, or return it to a caller that does"
            message += f". To drop it on purpose, name it _{stmt.name}"
            self._warn(ErrorCode.WARN_NOT_AWAITED, message, stmt.location, fixes)

    def _unused_result(
        self, stmt: ExpressionStatement, ends_lambda: bool, returnable: bool
    ) -> None:
        facts = stmt._unused
        assert facts is not None
        expr = stmt.expression
        name = _call_name(expr.expr if isinstance(expr, AwaitExpr) else expr)
        message = (
            f"The Result of {'this call' if name is None else repr(name)} is not "
            "used, so an error in it goes unnoticed. "
        )
        fixes: tuple[Fix, ...] = ()
        if ends_lambda:
            message += "To give it back from the lambda, write return in front of it"
            fixes = _return_fix(stmt)
        elif facts.propagates:
            message += "Write ? after the call to pass the error on, or use match"
            fixes = self._propagate_fix(stmt)
            if returnable:
                fixes += _return_fix(stmt)
        else:
            message += "Handle it with match, or stop on an error with .unwrap()"
        message += f". {_IGNORE_ON_PURPOSE}"
        self._warn(ErrorCode.WARN_UNUSED_RESULT, message, stmt.location, fixes)

    def _propagate_fix(self, stmt: ExpressionStatement) -> tuple[Fix, ...]:
        text = self._text()
        if text is None or not isinstance(stmt.expression, FunctionCall):
            return ()
        end = text.call_end(stmt.location)
        if end is None:
            return ()
        return (Fix("Pass the error on with '?'", (text.edit(end, end, "?"),)),)

    def _unused_value(
        self,
        stmt: ExpressionStatement,
        ends_lambda: bool,
        returnable: bool,
        in_test: bool,
    ) -> tuple[str, tuple[Fix, ...]]:
        """What to say about a dropped value: the cure its form points to."""
        facts = stmt._unused
        expr = stmt.expression
        value_type = expr._resolved_type
        assert facts is not None
        place = None if facts.place is None else _place_text(facts.place)
        compares = isinstance(expr, BinaryOp)
        if (
            isinstance(expr, BinaryOp)
            and place is not None
            and facts.assignable
            and not in_test
        ):
            return (
                f"'==' only compares, and the answer is not used. To change "
                f"'{place}', write one '=', as in {place} = ...",
                self._assign_fix(expr),
            )
        if isinstance(value_type, BoolType) and in_test:
            return (
                "This checks nothing: the answer is not used. Write assert in "
                "front of it",
                (insert_fix("Add 'assert'", [(stmt.location, "assert ")]),),
            )
        changed = written = ""
        if place is not None and not compares:
            changed = (
                f"{_maker(expr)} returns a new {value_type} and leaves '{place}' "
                "as it was; the new one is not used. "
            )
            written = self._written(stmt) or _sketch(expr, place)
            if facts.assignable and facts.captured:
                # An assignment would give the lambda an effect, which the
                # callback of `map` or `filter` may not have.
                return (
                    f"{changed}Write {place} = {written}, or use a for loop where "
                    f"the lambda may not change '{place}'",
                    (),
                )
            if facts.assignable:
                return (
                    f"{changed}Write {place} = {written}",
                    (
                        insert_fix(
                            f"Assign the result to '{place}'",
                            [(stmt.location, f"{place} = ")],
                        ),
                    ),
                )
        if ends_lambda:
            return (
                "This lambda returns nothing: a do ... end fn body needs 'return' "
                "to give its value back. Write return in front of it",
                _return_fix(stmt),
            )
        if returnable:
            return (
                "This value is not used, and the function goes on without it. To "
                "return it, write return in front of it",
                _return_fix(stmt),
            )
        if changed:
            named = f"{changed}Name it, as in let changed = {written}"
            if facts.declared_by_let:
                named += f", or declare '{place}' with var and assign to it"
            return named, ()
        if isinstance(value_type, FuncType) and isinstance(expr, Identifier):
            fixes: tuple[Fix, ...] = ()
            if not value_type.param_types and (
                value_type.effects or isinstance(value_type.return_type, UnitType)
            ):
                text = f"{expr.name}()"
                fixes = (_replace_name(expr, text),)
            return (f"'{expr.name}' is not called here. Write {expr.name}(...)", fixes)
        if isinstance(expr, FunctionCall):
            return (
                f"{_maker(expr)} only returns a value, and this line does not use "
                f"it. Use the value or delete the line. {_IGNORE_ON_PURPOSE}",
                (),
            )
        return (
            "This line computes a value, does not use it and does nothing else. "
            f"Use the value or delete the line. {_IGNORE_ON_PURPOSE}",
            (),
        )

    def _written(self, stmt: Statement) -> str | None:
        """The statement as the program has it, when it is a short whole line."""
        text = self._text()
        return None if text is None else text.line_from(stmt.location)

    def _assign_fix(self, comparison: BinaryOp) -> tuple[Fix, ...]:
        text = self._text()
        if text is None:
            return ()
        start = text.operator_before(comparison.right.location, "==")
        if start is None:
            return ()
        return (Fix("Assign with '='", (text.edit(start, start + 2, "="),)),)


def _pattern_problem(pattern: str, builtin: str) -> str | None:
    """Why the runtime refuses *pattern* whatever the text is, in its words."""
    from ._runtime_support import _compile_regex, _validate_regex_pattern

    try:
        _validate_regex_pattern(pattern, builtin)
        _compile_regex(pattern)
    except RuntimeError as error:
        return str(error)
    except (re.error, OverflowError) as error:
        return f"{builtin}: invalid pattern: {error}"
    return None


def _rounds_down(product: BinaryOp) -> bool:
    """``n / 10 * 10``: the multiple of 10 at or below ``n``."""
    for quotient, factor in (
        (product.left, product.right),
        (product.right, product.left),
    ):
        if isinstance(quotient, BinaryOp) and quotient.operator == "/":
            if _same_operand(quotient.right, factor):
                return True
    return False


def _same_operand(left: Expression, right: Expression) -> bool:
    if isinstance(left, IntegerLiteral) and isinstance(right, IntegerLiteral):
        return left.value == right.value
    return (
        place_root(left) is not None
        and place_root(right) is not None
        and _place_text(left) == _place_text(right)
    )


_TO_FLOAT_METHOD = re.compile(r"\s*\.\s*to_float\s*\(\s*\)")
_TO_FLOAT_CALL = re.compile(r"int_to_float\s*(?=\()")
# What a value without parentheses can follow and be followed by.
_BEFORE_VALUE = re.compile(r"(?:[=(,\[{:]|->|\b(?:return|then|else))[ \t]*$")
_AFTER_VALUE = re.compile(r"[ \t]*(?:[),\]}:\r\n]|$)")


def _float_division_fix(
    text: _SourceText, division: BinaryOp, conversion: FunctionCall | None
) -> tuple[str, Fix] | None:
    """The left operand as a Float, and the fix that writes it."""
    operator = text.operator_before(division.right.location, "/")
    if operator is None:
        return None
    signs = _leading_signs(division.left)
    span = text.operand_before(division.left.location, operator, signs)
    if span is None:
        return None
    start, end = span
    written = text.text[start:end]
    edits: list[TextEdit]
    if isinstance(division.left, IntegerLiteral) and written.isdigit():
        written += ".0"
        edits = [text.edit(end, end, ".0")]
    elif text.close_of(start) == end or isinstance(
        division.left, (FieldAccess, FunctionCall, Identifier, IndexAccess)
    ):
        written += ".to_float()"
        edits = [text.edit(end, end, ".to_float()")]
    else:
        written = f"int_to_float({written})"
        edits = [
            text.edit(start, start, "int_to_float("),
            text.edit(end, end, ")"),
        ]
    if conversion is not None:
        # `int_to_float(a / b)` takes an Int: the quotient is a Float already.
        removed = _conversion_edits(text, conversion)
        if removed is None:
            return None
        edits += removed
    return written, Fix("Divide as Floats", tuple(edits))


def _conversion_edits(
    text: _SourceText, conversion: FunctionCall
) -> list[TextEdit] | None:
    """The edits that leave only the argument of an ``int_to_float`` call."""
    argument = conversion.arguments[0]
    if conversion._method_call is None:
        if argument.name is not None:
            return None
        start = text.offset(conversion.location)
        call = _TO_FLOAT_CALL.match(text.text, start)
        close = None if call is None else text.close_of(call.end())
        if call is None or close is None:
            return None
        if text.stands_alone(start, close):
            return [
                text.edit(start, call.end() + 1, ""),
                text.edit(close - 1, close, ""),
            ]
        return [text.edit(start, call.end(), "")]
    opened = text.offset(argument.value.location)
    while True:
        while opened > 0 and text.text[opened - 1] in " \t\r\n":
            opened -= 1
        if opened == 0 or text.text[opened - 1] != "(":
            return None
        opened -= 1
        close = text.close_of(opened)
        call = None if close is None else _TO_FLOAT_METHOD.match(text.text, close)
        if close is not None and call is not None:
            break
    if text.stands_alone(opened, call.end()):
        return [
            text.edit(opened, opened + 1, ""),
            text.edit(close - 1, call.end(), ""),
        ]
    return [text.edit(close, call.end(), "")]


def _leading_signs(expression: Expression) -> int:
    """How many ``-`` and ``~`` the text of *expression* starts with."""
    signs = 0
    node: Any = expression
    while True:
        if isinstance(node, UnaryOp):
            signs += 1
            node = node.operand
        elif isinstance(node, BinaryOp):
            node = node.left
        elif isinstance(node, (FieldAccess, IndexAccess)):
            node = node.target
        elif isinstance(node, FunctionCall):
            node = node.arguments[0].value if node._method_call else node.function
        else:
            return signs


def _constructor_fix(note: UnreachableArm) -> tuple[Fix, ...]:
    """Write each constructor that the match spells in another case."""
    if str(note.misread[0][1]).endswith("(...)"):
        return ()
    renames = [
        (variable, constructor)
        for variable, constructor in note.misread
        if constructor is not None and not constructor.endswith("(...)")
    ]
    edits = tuple(
        TextEdit(
            variable.location.line,
            variable.location.column,
            variable.location.line,
            variable.location.column + len(variable.name),
            constructor,
        )
        for variable, constructor in renames
    )
    names = ", ".join(constructor for _variable, constructor in renames)
    return (Fix(f"Match {names}", edits),)


def _misread_name_in_use(
    node: MatchStatement | MatchExpr, note: UnreachableArm
) -> str | None:
    """A variable of *note* that its own arm reads, so it cannot just go."""
    misread = {id(variable) for variable, _constructor in note.misread}
    for arm in node.arms:
        names = {
            part.name
            for part in _nodes([arm.pattern])
            if isinstance(part, VariablePattern) and id(part) in misread
        }
        for part in _nodes([arm.guard, arm.body]) if names else ():
            if isinstance(part, Identifier) and part.name in names:
                return part.name
    return None


def _comparison_fix(
    node: MatchStatement | MatchExpr, cover: MatchArm, variable: VariablePattern
) -> tuple[Fix, ...]:
    """``| limit ->`` as ``| value when value == limit ->``, where a later arm
    still takes the other values."""
    alone = sum(arm.location is cover.location for arm in node.arms) == 1
    if cover.pattern is not variable or not alone:
        return ()
    if not any(
        arm.guard is None
        and arm is not cover
        and isinstance(arm.pattern, (VariablePattern, WildcardPattern))
        for arm in node.arms
    ):
        return ()
    used = {
        other.target if isinstance(other, AssignStatement) else other.name
        for other in _nodes([node])
        if isinstance(other, (AssignStatement, Identifier))
    }
    fresh = next((n for n in ("value", "other", "found") if n not in used), None)
    if fresh is None:
        return ()
    line, column = variable.location.line, variable.location.column
    edit = TextEdit(
        line,
        column,
        line,
        column + len(variable.name),
        f"{fresh} when {fresh} == {variable.name}",
    )
    return (Fix(f"Compare with '{variable.name}'", (edit,)),)


def _holds_async(type_: Any) -> bool:
    """Whether a value of *type_* is an async call, or a collection of them."""
    while isinstance(type_, (ListType, OptionType)):
        type_ = type_.element_type if isinstance(type_, ListType) else type_.value_type
    if isinstance(type_, TupleType):
        return any(map(_holds_async, type_.element_types))
    return isinstance(type_, AsyncType)


def _return_fix(stmt: Statement) -> tuple[Fix, ...]:
    return (insert_fix("Add 'return'", [(stmt.location, "return ")]),)


def _replace_name(name: Identifier, text: str) -> Fix:
    line, column = name.location.line, name.location.column
    edit = TextEdit(line, column, line, column + len(name.name), text)
    return Fix(f"Call '{name.name}'", (edit,))


def _call_name(expression: Expression) -> str | None:
    """The name a call is written with: ``append``, ``Math.sqrt``."""
    if isinstance(expression, Pipeline):
        stage = expression.stages[-1]
        if stage._call is not None:
            return _call_name(stage._call)
        callee = stage.function
    elif isinstance(expression, FunctionCall):
        if expression._method_call is not None:
            return expression._method_call
        callee = expression.function
    else:
        return None
    if isinstance(callee, FieldAccess) and isinstance(callee.target, TypeIdentifier):
        return f"{callee.target.name}.{callee.field_name}"
    return _place_text(callee) if place_root(callee) is not None else None


def _maker(expression: Expression) -> str:
    """What makes the value, as the subject of a sentence."""
    if isinstance(expression, WithExpr):
        return "'with'"
    name = _call_name(expression)
    return "This call" if name is None else f"'{name}'"


def _sketch(expression: Expression, place: str) -> str:
    """*expression* in short, as the right side of an assignment to *place*."""
    if isinstance(expression, WithExpr):
        return f"{place} with (...)"
    if isinstance(expression, FunctionCall):
        name = _call_name(expression)
        first = expression.arguments[0].value
        if name is not None and place_root(first) is not None:
            if expression._method_call is not None:
                return f"{place}.{name}({_dots(expression)})"
            rest = f", {_dots(expression)}" if _dots(expression) else ""
            return f"{name}({place}{rest})"
    return "..."


def _dots(call: FunctionCall) -> str:
    return "..." if len(call.arguments) > 1 else ""


_HANDLERS: dict[type, Callable[[_Linter, Any, _Body], None]] = {
    BinaryOp: _Linter._binary_op,
    ExpressionStatement: _Linter._expression_statement,
    LambdaExpr: _Linter._lambda,
    FunctionCall: _Linter._call,
    LetStatement: _Linter._async_binding,
    MatchExpr: _Linter._match,
    MatchStatement: _Linter._match,
    Pipeline: _Linter._pipeline,
    TypedHole: _Linter._hole,
    UnaryOp: _Linter._negation,
    VarStatement: _Linter._async_binding,
}


def typed_lint_warnings(program: Program, source: str | None) -> list[Diagnostic]:
    """W304 to W310 for one module that the type checker has checked."""
    return _Linter(program, source).run()
