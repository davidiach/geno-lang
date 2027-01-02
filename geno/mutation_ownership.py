"""Which collections a function or lambda owns (proposal 0019, section 3).

A unit is a function body or a lambda body. A name ``n`` is *owned* in a unit
when every collection it ever holds was allocated by the unit itself and none
of them can be reached through any other storage while the unit runs. The
effect checker masks writes into an owned collection's top-level slots
(``n[i] = e``) and calls of a mutating builtin on it (``vec_push(n, e)``),
because no caller can observe them.

The test is flow-insensitive and keyed by name. ``n`` is owned when:

- **O0.** the unit declares ``var n = e`` or ``let n = e`` (with or without a
  type annotation) with ``e`` a fresh expression, outside every nested lambda;
- **O1.** ``n`` is not a parameter of the unit;
- **O2.** every declaration of ``n`` in the unit, in any block, is such a fresh
  ``var`` or ``let`` (a destructure, or a ``for``, pattern or comprehension
  variable named ``n`` disqualifies it);
- **O3.** every plain assignment ``n = e`` has ``e`` a fresh expression;
- **O4.** ``n`` does not occur in any lambda nested in the unit, as an
  identifier, an assignment target, a declaration or a parameter;
- **O5.** every other occurrence of ``n`` is in a permitted position:

  - **P1.** the root of a write statement's target (``n[i] = e``,
    ``n[i].f = e``);
  - **P2.** the target of an index read ``n[i]``;
  - **P3.** an argument a builtin only borrows (``BORROWED_ARGUMENT_NAMES``),
    matched by position or by parameter name; a pipeline passes its value as
    an argument of the stage call (spec 7.7), so ``n |> array_to_list`` and
    ``n |> array_get(_, 0)`` put ``n`` in the parameter it fills;
  - **P4.** the container operand of ``in`` (and so of ``not in``);
  - **P5.** the iterable of a ``for`` statement or a list comprehension;
  - **P6.** a return position: the operand of a ``return`` that ends the unit,
    the body of an expression-bodied lambda, and recursively an element of a
    tuple or list literal, an argument of a constructor call, or a branch
    value of a ``match`` or ``if`` expression that is itself in a return
    position;
  - **P7.** a value only rendered or compared: the argument of ``print`` or
    ``to_string``, an f-string interpolation, or an operand of ``==`` or
    ``!=``.

  Every other occurrence is an escape: an argument to a user function or to a
  builtin parameter that is not borrowed, an initializer, the right side of an
  assignment, a value stored by a write, an element of a literal or
  constructor that is not returned, a pipeline value that fills a parameter
  that is not borrowed (``n |> helper``), a match scrutinee, an operand of any
  other operator, of ``?`` or of ``await``, a field access target, a callee,
  and so on.

A *fresh expression* is a call that the checker resolved to one of the
``FRESH_COLLECTION_BUILTINS`` (``FunctionCall._resolved_builtin_name``). So the
analysis runs after the unit has been type-checked: a user function or a local
binding that shadows ``array_new`` is not fresh, and method spellings the
checker rewrote (``v.push(x)`` into ``vec_push(v, x)``) are plain builtin
calls by then.

The parser represents each branch of a ``match`` or ``if`` expression as a
``ReturnStatement`` holding the branch value. Those are not returns from the
unit: their value goes wherever the expression goes, so they take the
expression's position (P6 only when the expression itself is returned).

The analysis is conservative by construction. Merging every binding that
shares a name can only remove names, and so can every escape. Each
``Statement``, ``Expression`` and ``Pattern`` class in ``geno.ast_nodes`` has
an explicit handler (``geno/tests/test_mutation_ownership.py`` enumerates
them); a node of any other class makes the whole unit own nothing.

``owned_names`` reports a name only if O0 holds, so a name the unit merely
captures or reads from module scope is never owned. It is a standalone,
pure-AST query: the checker still requires a masked write's root to be
unit-local by its own scope chain.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal

from .ast_nodes import (
    AssertStatement,
    AssignStatement,
    AwaitExpr,
    BinaryOp,
    BooleanLiteral,
    BreakStatement,
    ConstructorCall,
    ConstructorPattern,
    ContinueStatement,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FieldAssignStatement,
    FloatLiteral,
    ForStatement,
    FStringExpr,
    FunctionCall,
    FunctionDef,
    Identifier,
    IfStatement,
    IndexAccess,
    IndexAssignStatement,
    IntegerLiteral,
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListLiteral,
    ListPattern,
    LiteralPattern,
    MapLiteral,
    MatchArm,
    MatchExpr,
    MatchStatement,
    Parameter,
    Pattern,
    PatternDestructureStatement,
    Pipeline,
    PipelineStage,
    PlaceholderExpr,
    PropagateExpr,
    RestPattern,
    ReturnStatement,
    Statement,
    StringLiteral,
    TupleDestructureStatement,
    TupleExpr,
    TuplePattern,
    TypedHole,
    TypeIdentifier,
    UnaryOp,
    VariablePattern,
    VarStatement,
    WhileStatement,
    WildcardPattern,
    WithExpr,
    else_if_chain,
)
from .builtin_registry import (
    BORROWED_ARGUMENT_NAMES,
    BORROWED_ARGUMENT_POSITIONS,
    BUILTIN_REGISTRY,
    FRESH_COLLECTION_BUILTINS,
    MUTATED_ARGUMENTS,
    BuiltinSpec,
)
from .parser_patterns import pattern_bound_names
from .types import (
    BoolType,
    BytesType,
    FloatType,
    FuncType,
    IntType,
    ListType,
    MapType,
    StringType,
    UnitType,
)

__all__ = [
    "CollectionGrowth",
    "function_owned_names",
    "is_fresh_expression",
    "lambda_owned_names",
    "mutated_argument",
    "mutated_stage_argument",
    "owned_growth",
    "owned_names",
]


# Builtins that turn their one argument into text and keep nothing (P7).
_RENDERING_BUILTINS = frozenset({"print", "to_string"})

_SCALAR_TYPES = (IntType, FloatType, StringType, BytesType, BoolType, UnitType)
_CONTAINER_TYPES = (ListType, MapType)


def owned_names(
    body: Sequence[Statement] | Expression, params: Iterable[Parameter]
) -> frozenset[str]:
    """Return the names the unit with this body and these parameters owns.

    *body* is a function's or block lambda's statements, or an
    expression-bodied lambda's expression. Run it after the unit has been
    type-checked, so that builtin calls are resolved.
    """
    walker = _OwnershipWalker()
    for param in params:
        walker.disqualify(param.name)
    if isinstance(body, Expression):
        walker.expression(body, returned=True)
    else:
        walker.block(body, returned=True)
    return walker.result()


def function_owned_names(defn: FunctionDef) -> frozenset[str]:
    """Return the names a function (top-level, impl method, async) owns.

    Parameter defaults run in the declaration's global scope, not in the
    function body, so they take no part.
    """
    return owned_names(defn.body, defn.params)


def lambda_owned_names(expr: LambdaExpr) -> frozenset[str]:
    """Return the names a lambda owns, treating its body as its own unit."""
    if expr.block_body is not None:
        return owned_names(expr.block_body, expr.params)
    if expr.body is not None:
        return owned_names(expr.body, expr.params)
    return frozenset()


def is_fresh_expression(expr: Expression) -> bool:
    """Is *expr* a call the checker resolved to an allocating builtin?"""
    if not isinstance(expr, FunctionCall):
        return False
    return _resolved_builtin(expr) in FRESH_COLLECTION_BUILTINS


def _resolved_builtin(expr: FunctionCall) -> str | None:
    """The builtin *expr* calls, if the checker resolved its callee to one.

    The callee must still be the identifier the checker resolved: a call it
    re-targeted afterwards (proposal 0010 overloads) keeps no stale name.
    """
    name: str | None = expr._resolved_builtin_name
    callee = expr.function
    if name is None or not isinstance(callee, Identifier) or callee.name != name:
        return None
    return name


class _BuiltinUse:
    """What a builtin does with its arguments, read from its signature.

    No builtin keeps a List or Map it is given, or returns it: it may return
    or store their elements, or a new collection of them. A mutating builtin
    copies what it stores, so one that returns a scalar keeps nothing at all.
    """

    def __init__(self, spec: BuiltinSpec, signature: FuncType) -> None:
        returned = signature.return_type
        self.makes_new = isinstance(returned, _CONTAINER_TYPES)
        self.calls_back = signature.effect_polymorphic or any(
            isinstance(param, FuncType) for param in signature.param_types
        )
        # The parameters declared as a List or Map.
        self.collections = frozenset(
            index
            for index, param in enumerate(signature.param_types)
            if isinstance(param, _CONTAINER_TYPES)
        )
        self.borrowed = (
            frozenset(range(len(signature.param_types)))
            if isinstance(returned, _SCALAR_TYPES)
            else self.collections
        )
        self._param_names = tuple(spec.source_param_names)

    def names(self, positions: frozenset[int]) -> frozenset[str]:
        """The names of the parameters at *positions*."""
        return frozenset(
            name for index, name in enumerate(self._param_names) if index in positions
        )


@cache
def _builtin_uses() -> dict[str, _BuiltinUse]:
    return {
        spec.source_name: _BuiltinUse(spec, spec.signature)
        for spec in BUILTIN_REGISTRY.values()
        if spec.signature is not None
    }


def _builtin_use(name: str | None) -> _BuiltinUse | None:
    return None if name is None else _builtin_uses().get(name)


def mutated_argument(call: FunctionCall) -> Expression | None:
    """The collection a mutating builtin's *call* writes, when it is certain.

    None for any other call, and where matching the argument to its parameter
    would need the checker's full rule: a positional argument after a named
    one fills the first free slot.
    """
    written = MUTATED_ARGUMENTS.get(_resolved_builtin(call) or "")
    if written is None:
        return None
    name, position = written
    collection = next((arg.value for arg in call.arguments if arg.name == name), None)
    for index, argument in enumerate(call.arguments):
        if argument.name is not None:
            break
        if index == position:
            collection = argument.value
    if isinstance(collection, PlaceholderExpr):
        return collection._piped_value
    return collection


def mutated_stage_argument(
    stage: PipelineStage, piped: Expression | None
) -> Expression | None:
    """The collection a mutating builtin's pipeline *stage* writes, if known.

    *piped* is the expression the stage receives, or None for a later stage,
    which receives the value the stage before it returned.
    """
    written = MUTATED_ARGUMENTS.get(_stage_builtin(stage) or "")
    if written is None:
        return None
    _name, position = written
    placeholders = _stage_placeholders(stage)
    if position in (placeholders or {0}):
        return piped
    index = position if placeholders else position - 1
    return stage.arguments[index] if index < len(stage.arguments) else None


def _stage_builtin(stage: PipelineStage) -> str | None:
    """The builtin a pipeline stage calls, if the checker resolved it to one."""
    callee = stage.function
    if not isinstance(callee, Identifier):
        return None
    name: str | None = callee._resolved_builtin_name
    if name is None or callee.name != name:
        return None
    return name


def _stage_borrowed_positions(stage: PipelineStage) -> frozenset[int]:
    """The parameter positions of a stage's builtin that only borrow."""
    builtin = _stage_builtin(stage)
    if builtin is None:
        return frozenset()
    positions: frozenset[int] = BORROWED_ARGUMENT_POSITIONS.get(builtin, frozenset())
    return positions


def _stage_placeholders(stage: PipelineStage) -> frozenset[int]:
    """The parameter positions a stage's ``_`` placeholders fill."""
    return frozenset(
        index
        for index, argument in enumerate(stage.arguments)
        if isinstance(argument, PlaceholderExpr)
    )


def _stage_borrows_piped_value(stage: PipelineStage) -> bool:
    """Does every parameter the piped value fills only borrow it?"""
    borrowed = _stage_borrowed_positions(stage)
    filled = _stage_placeholders(stage) or frozenset({0})
    return bool(borrowed) and filled <= borrowed


class _OwnershipWalker:
    """One pass over a unit, collecting fresh names and disqualified names.

    ``returned`` says whether a value in this position is the unit's result
    (P6). For statements it says whether a ``ReturnStatement`` there returns
    from the unit, which is false inside a ``match`` expression that is not
    itself returned.
    """

    def __init__(self) -> None:
        self._fresh_names: set[str] = set()
        self._disqualified: set[str] = set()
        self._lambda_depth = 0
        self._incomplete = False

    def result(self) -> frozenset[str]:
        if self._incomplete:
            return frozenset()
        return frozenset(self._fresh_names - self._disqualified)

    # -- names ------------------------------------------------------------

    def disqualify(self, name: str | None) -> None:
        if name is not None:
            self._disqualified.add(name)

    def _declare_var(self, name: str, value: Expression) -> None:
        self._declare(name, value)

    def _declare_let(self, name: str, value: Expression) -> None:
        self._declare(name, value)

    def _declare(self, name: str, value: Expression) -> None:
        if self._lambda_depth == 0 and is_fresh_expression(value):
            self._fresh_names.add(name)
        else:
            self.disqualify(name)

    def _reassign(self, name: str, value: Expression) -> None:
        if self._lambda_depth > 0 or not is_fresh_expression(value):
            self.disqualify(name)

    # -- positions --------------------------------------------------------

    def _value(self, expr: Expression | None) -> None:
        """Visit an expression whose value may go anywhere (an escape)."""
        if expr is not None:
            self.expression(expr, returned=False)

    def _permitted(self, expr: Expression) -> None:
        """Visit an operand in a permitted position (P1 to P5, and P7).

        Only a bare name is permitted there; any other expression is visited
        as an escape, so `array_length(if c then a else b end if)` still
        counts `a` and `b` as escaping.
        """
        if isinstance(expr, PlaceholderExpr) and expr._piped_value is not None:
            expr = expr._piped_value
        if isinstance(expr, Identifier) and self._lambda_depth == 0:
            return
        self._value(expr)

    def _rendered(self, expr: Expression) -> None:
        """Visit a value that is only turned into text or compared (P7)."""
        self._permitted(expr)

    def _write_target(self, target: Expression) -> None:
        """Visit a write's container chain `r s1 ... sk`, whose root is P1."""
        node = target
        while True:
            if isinstance(node, IndexAccess):
                self._value(node.index)
                node = node.target
            elif isinstance(node, FieldAccess):
                node = node.target
            else:
                break
        self._permitted(node)

    # -- dispatch ---------------------------------------------------------

    def block(self, statements: Sequence[Statement], returned: bool) -> None:
        for statement in statements:
            self.statement(statement, returned)

    def statement(self, stmt: Statement, returned: bool) -> None:
        handler = _STATEMENT_HANDLERS.get(type(stmt))
        if handler is None:
            self._incomplete = True
            return
        handler(self, stmt, returned)

    def expression(self, expr: Expression, returned: bool) -> None:
        handler = _EXPRESSION_HANDLERS.get(type(expr))
        if handler is None:
            self._incomplete = True
            return
        handler(self, expr, returned)

    def pattern(self, pattern: Pattern) -> None:
        handler = _PATTERN_HANDLERS.get(type(pattern))
        if handler is None:
            self._incomplete = True
            return
        handler(self, pattern)

    def _arm(self, arm: MatchArm, returned: bool) -> None:
        self.pattern(arm.pattern)
        self._value(arm.guard)
        self.block(arm.body, returned)

    # -- statements -------------------------------------------------------

    def _let_statement(self, stmt: LetStatement, _returned: bool) -> None:
        self._value(stmt.value)
        self._declare_let(stmt.name, stmt.value)

    def _var_statement(self, stmt: VarStatement, _returned: bool) -> None:
        self._value(stmt.value)
        self._declare_var(stmt.name, stmt.value)

    def _tuple_destructure(
        self, stmt: TupleDestructureStatement, _returned: bool
    ) -> None:
        self._value(stmt.value)
        for name in stmt.names:
            self.disqualify(name)

    def _pattern_destructure(
        self, stmt: PatternDestructureStatement, _returned: bool
    ) -> None:
        self._value(stmt.value)
        for name in pattern_bound_names(stmt.pattern):
            self.disqualify(name)

    def _assign_statement(self, stmt: AssignStatement, _returned: bool) -> None:
        self._value(stmt.value)
        self._reassign(stmt.target, stmt.value)

    def _index_assign_statement(
        self, stmt: IndexAssignStatement, _returned: bool
    ) -> None:
        self._write_target(stmt.target)
        self._value(stmt.index)
        self._value(stmt.value)

    def _field_assign_statement(
        self, stmt: FieldAssignStatement, _returned: bool
    ) -> None:
        self._write_target(stmt.target)
        self._value(stmt.value)

    def _if_statement(self, stmt: IfStatement, returned: bool) -> None:
        chain = else_if_chain(stmt)
        for link in chain:
            self._value(link.condition)
            self.block(link.then_body, returned)
        self.block(chain[-1].else_body, returned)

    def _while_statement(self, stmt: WhileStatement, returned: bool) -> None:
        self._value(stmt.condition)
        self.block(stmt.body, returned)

    def _for_statement(self, stmt: ForStatement, returned: bool) -> None:
        self._permitted(stmt.iterable)
        self.disqualify(stmt.variable)
        self.block(stmt.body, returned)

    def _match_statement(self, stmt: MatchStatement, returned: bool) -> None:
        self._value(stmt.scrutinee)
        for arm in stmt.arms:
            self._arm(arm, returned)

    def _return_statement(self, stmt: ReturnStatement, returned: bool) -> None:
        if stmt.value is not None:
            self.expression(stmt.value, returned)

    def _no_operands(self, _node: Any, _returned: bool) -> None:
        """Break, continue and literals mention no name."""

    def _placeholder(self, expr: PlaceholderExpr, _returned: bool) -> None:
        self._value(expr._piped_value)

    def _expression_statement(self, stmt: ExpressionStatement, _returned: bool) -> None:
        self._value(stmt.expression)

    def _assert_statement(self, stmt: AssertStatement, _returned: bool) -> None:
        self._value(stmt.expression)

    # -- expressions ------------------------------------------------------

    def _identifier(self, expr: Identifier | TypeIdentifier, returned: bool) -> None:
        if self._lambda_depth > 0 or not returned:
            self.disqualify(expr.name)

    def _fstring(self, expr: FStringExpr, _returned: bool) -> None:
        for part in expr.parts:
            if not isinstance(part, str):
                self._rendered(part)

    def _sequence(self, expr: ListLiteral | TupleExpr, returned: bool) -> None:
        for element in expr.elements:
            self.expression(element, returned)

    def _map_literal(self, expr: MapLiteral, _returned: bool) -> None:
        for entry in expr.entries:
            self._value(entry.key)
            self._value(entry.value)

    def _list_comprehension(self, expr: ListComprehension, _returned: bool) -> None:
        self._permitted(expr.iterable)
        self.disqualify(expr.variable)
        self._value(expr.element_expr)
        self._value(expr.condition)

    def _await(self, expr: AwaitExpr, _returned: bool) -> None:
        self._value(expr.expr)

    def _binary_op(self, expr: BinaryOp, _returned: bool) -> None:
        if expr.operator in ("==", "!="):
            self._rendered(expr.left)
            self._rendered(expr.right)
            return
        self._value(expr.left)
        if expr.operator == "in":
            self._permitted(expr.right)
        else:
            self._value(expr.right)

    def _unary_op(self, expr: UnaryOp, _returned: bool) -> None:
        self._value(expr.operand)

    def _function_call(self, expr: FunctionCall, _returned: bool) -> None:
        self._value(expr.function)
        builtin = _resolved_builtin(expr)
        if builtin in _RENDERING_BUILTINS:
            for arg in expr.arguments:
                self._rendered(arg.value)
            return
        borrowed_names, borrowed_positions = self._borrowed_parameters(builtin or "")
        named_seen = False
        for index, arg in enumerate(expr.arguments):
            if arg.name is not None:
                named_seen = True
                borrowed = arg.name in borrowed_names
            else:
                # A positional argument after a named one fills the first
                # free slot; rather than repeat that rule, treat it as an
                # escape.
                borrowed = not named_seen and index in borrowed_positions
            if borrowed:
                self._permitted(arg.value)
            else:
                self._value(arg.value)

    def _borrowed_parameters(
        self, builtin: str
    ) -> tuple[frozenset[str], frozenset[int]]:
        """The names and positions of the parameters *builtin* borrows (P3)."""
        return (
            BORROWED_ARGUMENT_NAMES.get(builtin, frozenset()),
            BORROWED_ARGUMENT_POSITIONS.get(builtin, frozenset()),
        )

    def _index_access(self, expr: IndexAccess, _returned: bool) -> None:
        self._permitted(expr.target)
        self._value(expr.index)

    def _field_access(self, expr: FieldAccess, _returned: bool) -> None:
        self._value(expr.target)

    def _pipeline(self, expr: Pipeline, _returned: bool) -> None:
        # `x |> f(args)` passes `x` as an argument of the stage call (spec
        # 7.7): at each `_` placeholder, or else as the first argument. So the
        # initial value and every written argument take the position of the
        # parameter they fill, as in a call. Later stages receive the
        # previous stage's result, which is no name of this unit.
        stages = expr.stages
        first_call = stages[0]._call if stages else None
        if first_call is not None and _resolved_builtin(first_call) is not None:
            pass  # visited where the call's `_` stands
        elif stages and _stage_borrows_piped_value(stages[0]):
            self._permitted(expr.initial)
        elif stages and _stage_builtin(stages[0]) in _RENDERING_BUILTINS:
            self._rendered(expr.initial)
        else:
            self._value(expr.initial)
        for stage in stages:
            if stage._call is not None:
                self._value(stage._call)
                continue
            self._value(stage.function)
            borrowed = _stage_borrowed_positions(stage)
            piped_first = not _stage_placeholders(stage)
            for index, argument in enumerate(stage.arguments):
                position = index + 1 if piped_first else index
                if position in borrowed:
                    self._permitted(argument)
                else:
                    self._value(argument)

    def _lambda(self, expr: LambdaExpr, _returned: bool) -> None:
        # O4: every name a nested lambda mentions or declares is disqualified,
        # which the depth makes every handler do.
        self._lambda_depth += 1
        try:
            for param in expr.params:
                self.disqualify(param.name)
                self._value(param.default_value)
            if expr.block_body is not None:
                self.block(expr.block_body, returned=False)
            self._value(expr.body)
        finally:
            self._lambda_depth -= 1

    def _match_expr(self, expr: MatchExpr, returned: bool) -> None:
        self._value(expr.scrutinee)
        for arm in expr.arms:
            # Each arm's `ReturnStatement` is the branch value, not a return
            # from the unit: it takes this expression's position.
            self._arm(arm, returned)

    def _constructor_call(self, expr: ConstructorCall, returned: bool) -> None:
        for argument in expr.arguments:
            self.expression(argument, returned)

    def _typed_hole(self, expr: TypedHole, _returned: bool) -> None:
        self._value(expr.constraint)

    def _propagate(self, expr: PropagateExpr, _returned: bool) -> None:
        self._value(expr.operand)

    def _with_expr(self, expr: WithExpr, _returned: bool) -> None:
        self._value(expr.target)
        for _field_name, update in expr.updates:
            self._value(update)

    # -- patterns ---------------------------------------------------------

    def _no_bindings(self, _pattern: Pattern) -> None:
        """Wildcard and literal patterns bind nothing."""

    def _variable_pattern(self, pattern: VariablePattern) -> None:
        self.disqualify(pattern.name)

    def _rest_pattern(self, pattern: RestPattern) -> None:
        self.disqualify(pattern.name)

    def _constructor_pattern(self, pattern: ConstructorPattern) -> None:
        for subpattern in pattern.subpatterns:
            self.pattern(subpattern)

    def _sequence_pattern(self, pattern: ListPattern | TuplePattern) -> None:
        for element in pattern.elements:
            self.pattern(element)


_GrowthOperation = Literal["append", "extend", "insert"]


@dataclass(frozen=True)
class CollectionGrowth:
    """An assignment that adds to a List or Map only its variable holds.

    ``append`` adds one element, ``extend`` the elements of a list, and
    ``insert`` a key with its value.
    """

    operation: _GrowthOperation
    operands: tuple[Expression, ...]


def owned_growth(defn: FunctionDef) -> dict[int, CollectionGrowth]:
    """Map the assignments that can change a private collection in place.

    The keys are assignment IDs. Unlike effect inference, this proof is about
    a particular statement, not the whole lifetime of a name. A collection can
    be handed off after building it. No List or Map becomes mutable in the
    language or in the effect checker.
    """
    walker = _GrowthWalker()
    for param in defn.params:
        walker.disqualify(param.name)
    walker.block(defn.body, returned=True)
    return {} if walker._incomplete else walker.sites


class _GrowthWalker(_OwnershipWalker):
    """Track fresh list and map literals until their first possible escape.

    Disqualification is permanent across branches, including shadowing.
    An escape later in a loop can expose the collection to the next iteration,
    so defer each site until the outermost loop *inside* its declaration
    has been checked. A literal declared inside a loop starts fresh each
    iteration, even if its completed value escapes at the end of the body.
    """

    def __init__(self) -> None:
        super().__init__()
        self.sites: dict[int, CollectionGrowth] = {}
        self._depth: dict[str, int] = {}
        self._loops: list[list[tuple[AssignStatement, CollectionGrowth]]] = []

    def _declare_var(self, name: str, value: Expression) -> None:
        if (
            self._lambda_depth
            or name in self._depth
            or not isinstance(value, (ListLiteral, MapLiteral))
        ):
            self.disqualify(name)
        else:
            self._depth[name] = len(self._loops)

    def _declare_let(self, name: str, value: Expression) -> None:
        self.disqualify(name)

    def block(self, statements: Sequence[Statement], returned: bool) -> None:
        super().block(statements, returned)
        for stmt in statements:
            if isinstance(stmt, VarStatement):
                self.disqualify(stmt.name)

    def statement(self, stmt: Statement, returned: bool) -> None:
        if isinstance(stmt, (WhileStatement, ForStatement)):
            # A for iterator retains the original collection throughout the loop.
            if isinstance(stmt, ForStatement) and isinstance(stmt.iterable, Identifier):
                self.disqualify(stmt.iterable.name)
            self._loops.append([])
            super().statement(stmt, returned)
            for assignment, pending in self._loops.pop():
                if assignment.target not in self._disqualified:
                    self.sites[id(assignment)] = pending
            return
        if isinstance(stmt, AssignStatement):
            name = stmt.target
            growth = _growth(stmt)
            if growth is not None and not self._lambda_depth and name in self._depth:
                # An operand can leak the collection, e.g. via a callback.
                for operand in growth.operands:
                    self._value(operand)
                if name not in self._disqualified:
                    depth = self._depth[name]
                    if depth == len(self._loops):
                        self.sites[id(stmt)] = growth
                    else:
                        self._loops[depth].append((stmt, growth))
                return
            self.disqualify(name)
        super().statement(stmt, returned)

    def _borrowed_parameters(
        self, builtin: str
    ) -> tuple[frozenset[str], frozenset[int]]:
        """Every builtin also borrows what it takes as a List or Map."""
        names, positions = super()._borrowed_parameters(builtin)
        use = _builtin_use(builtin)
        if use is None:
            return names, positions
        return names | use.names(use.collections), positions | use.collections


# The builtins that return their first argument with something added to it.
_GROWTH_BUILTINS: dict[str, _GrowthOperation] = {
    "append": "append",
    "concat": "extend",
    "map_insert": "insert",
}


def _growth(stmt: AssignStatement) -> CollectionGrowth | None:
    """What *stmt* adds to its own target, as ``xs = xs + more`` does."""
    value = stmt.value
    if value._float_promotion is not None:
        return None  # unchecked, or widened as a whole
    if isinstance(value, BinaryOp) and value.operator == "+":
        builtin = value._resolved_builtin_name
        arguments = [value.left, value.right]
    elif isinstance(value, FunctionCall):
        builtin = _resolved_builtin(value)
        params = BUILTIN_REGISTRY[builtin].source_param_names if builtin else ()
        if len(params) != len(value.arguments) or any(
            argument.name not in (None, param)
            for argument, param in zip(value.arguments, params)
        ):
            return None
        arguments = [argument.value for argument in value.arguments]
    else:
        return None
    operation = _GROWTH_BUILTINS.get(builtin or "")
    if operation is None:
        return None
    collection, *operands = arguments
    if (
        not isinstance(collection, Identifier)
        or collection.name != stmt.target
        or not isinstance(collection._resolved_type, _CONTAINER_TYPES)
    ):
        return None
    return CollectionGrowth(operation, tuple(operands))


_NodeHandler = Callable[[_OwnershipWalker, Any, bool], None]

_STATEMENT_HANDLERS: dict[type[Statement], _NodeHandler] = {
    LetStatement: _OwnershipWalker._let_statement,
    VarStatement: _OwnershipWalker._var_statement,
    TupleDestructureStatement: _OwnershipWalker._tuple_destructure,
    PatternDestructureStatement: _OwnershipWalker._pattern_destructure,
    AssignStatement: _OwnershipWalker._assign_statement,
    IndexAssignStatement: _OwnershipWalker._index_assign_statement,
    FieldAssignStatement: _OwnershipWalker._field_assign_statement,
    IfStatement: _OwnershipWalker._if_statement,
    WhileStatement: _OwnershipWalker._while_statement,
    ForStatement: _OwnershipWalker._for_statement,
    MatchStatement: _OwnershipWalker._match_statement,
    ReturnStatement: _OwnershipWalker._return_statement,
    BreakStatement: _OwnershipWalker._no_operands,
    ContinueStatement: _OwnershipWalker._no_operands,
    ExpressionStatement: _OwnershipWalker._expression_statement,
    AssertStatement: _OwnershipWalker._assert_statement,
}

_EXPRESSION_HANDLERS: dict[type[Expression], _NodeHandler] = {
    IntegerLiteral: _OwnershipWalker._no_operands,
    FloatLiteral: _OwnershipWalker._no_operands,
    StringLiteral: _OwnershipWalker._no_operands,
    BooleanLiteral: _OwnershipWalker._no_operands,
    FStringExpr: _OwnershipWalker._fstring,
    Identifier: _OwnershipWalker._identifier,
    # Constructor names are capitalised, so this cannot name a `var`; it is
    # treated as an identifier anyway, which can only remove names.
    TypeIdentifier: _OwnershipWalker._identifier,
    ListLiteral: _OwnershipWalker._sequence,
    MapLiteral: _OwnershipWalker._map_literal,
    ListComprehension: _OwnershipWalker._list_comprehension,
    AwaitExpr: _OwnershipWalker._await,
    BinaryOp: _OwnershipWalker._binary_op,
    UnaryOp: _OwnershipWalker._unary_op,
    FunctionCall: _OwnershipWalker._function_call,
    IndexAccess: _OwnershipWalker._index_access,
    FieldAccess: _OwnershipWalker._field_access,
    Pipeline: _OwnershipWalker._pipeline,
    PlaceholderExpr: _OwnershipWalker._placeholder,
    LambdaExpr: _OwnershipWalker._lambda,
    MatchExpr: _OwnershipWalker._match_expr,
    ConstructorCall: _OwnershipWalker._constructor_call,
    TupleExpr: _OwnershipWalker._sequence,
    TypedHole: _OwnershipWalker._typed_hole,
    PropagateExpr: _OwnershipWalker._propagate,
    WithExpr: _OwnershipWalker._with_expr,
}

_PATTERN_HANDLERS: dict[type[Pattern], Callable[[_OwnershipWalker, Any], None]] = {
    WildcardPattern: _OwnershipWalker._no_bindings,
    VariablePattern: _OwnershipWalker._variable_pattern,
    ConstructorPattern: _OwnershipWalker._constructor_pattern,
    LiteralPattern: _OwnershipWalker._no_bindings,
    ListPattern: _OwnershipWalker._sequence_pattern,
    TuplePattern: _OwnershipWalker._sequence_pattern,
    RestPattern: _OwnershipWalker._rest_pattern,
}
