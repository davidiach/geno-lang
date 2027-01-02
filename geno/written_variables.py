"""Which reads and bindings copy, so that a field write changes one variable.

A field write ``v.a.b = e`` changes one record in place. Every backend copies
each part below the variable before it writes there (``_geno_own_field`` in
compiled Python, ``_genoOwnField`` in JavaScript, ``_own_write_path`` in the
interpreter). So the only value that is ever changed while something else
could hold it is the one that ``v`` itself holds. Call a variable *written*
when it is the root of a field write. It is then enough that no other place
holds the value of a written variable:

- a value bound to a written variable is copied, one level deep, unless the
  expression makes a new one (a literal, a constructor call, ``append``);
- a read of a written variable that keeps the value copies it, one level deep.
  A read that only looks at it does not: ``v.a``, ``v[i]``, ``v == w``, a
  ``for`` loop's iterable, a builtin that returns a number.

No other binding, argument or literal copies anything, whatever its type.

The checker lets only a ``var`` be written, so the written variables of a
definition are all declared inside it, and each definition is its own unit.
Names are merged across its scopes, which only adds copies. A pattern variable
that names the whole value of a written variable is an alias: it shows later
writes, as the language says, so reading it copies as well.

``mark_reads`` records these copies in the tree. It answers False when a write
does not start at a variable (``xs.head().x = 1`` writes the element that the
list holds): then they are not enough, and every binding of the program must
copy its value deeply.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from functools import cache
from typing import Any

from .ast_nodes import (
    AssertStatement,
    AssignStatement,
    AwaitExpr,
    BinaryOp,
    ConstructorCall,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FieldAssignStatement,
    ForStatement,
    FStringExpr,
    FunctionCall,
    Identifier,
    IndexAccess,
    IndexAssignStatement,
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListLiteral,
    MapLiteral,
    MatchArm,
    MatchExpr,
    MatchStatement,
    PatternDestructureStatement,
    Pipeline,
    PlaceholderExpr,
    ReturnStatement,
    TupleDestructureStatement,
    TupleExpr,
    UnaryOp,
    VariablePattern,
    VarStatement,
    WithExpr,
    _public_ast_field_names,
)
from .builtin_registry import BUILTIN_REGISTRY, BuiltinSpec
from .mutation_ownership import _resolved_builtin, _stage_builtin, _stage_placeholders
from .parser_patterns import pattern_bound_names
from .types import (
    AnyType,
    BoolType,
    BytesType,
    FloatType,
    FuncType,
    IntType,
    ListType,
    MapType,
    StringType,
    Type,
    TypeParam,
    TypeVar,
    UnitType,
    UserType,
)

__all__ = ["field_write_root", "mark_reads"]

_SCALAR_TYPES = (IntType, FloatType, StringType, BytesType, BoolType, UnitType)
_CONTAINER_TYPES = (ListType, MapType)
# A value of any other type is never changed in place: a write through a tuple
# rebinds the variable to a rebuilt tuple.
_WRITABLE_TYPES = (UserType, ListType, MapType, AnyType, TypeVar, TypeParam)
_PRIMITIVES = (str, int, float, bool, bytes, type(None))
_NEW_VALUE_NODES = (
    BinaryOp,
    ConstructorCall,
    FStringExpr,
    ListComprehension,
    ListLiteral,
    MapLiteral,
    TupleExpr,
    UnaryOp,
    WithExpr,
)


def field_write_root(stmt: FieldAssignStatement) -> Expression:
    """The expression a field write's path starts from."""
    root = stmt.target
    while isinstance(root, (FieldAccess, IndexAccess)):
        root = root.target
    return root


def mark_reads(definition: Any, writes: Iterable[FieldAssignStatement]) -> bool:
    """Mark the copies that *definition*, which holds *writes*, needs."""
    roots = [field_write_root(stmt) for stmt in writes]
    written = {root.name for root in roots if isinstance(root, Identifier)}
    declared: set[str] = set()
    captured: set[str] = set()
    for node in _nodes(definition):
        if isinstance(node, VarStatement):
            declared.add(node.name)
        elif isinstance(node, TupleDestructureStatement) and node.mutable:
            declared.update(node.names)
        elif isinstance(node, PatternDestructureStatement) and node.mutable:
            declared.update(pattern_bound_names(node.pattern))
        elif isinstance(node, LambdaExpr):
            for inner in _nodes(node):
                if isinstance(inner, Identifier):
                    captured.add(inner.name)
                elif isinstance(inner, AssignStatement):
                    captured.add(inner.target)
    aliases: set[str] = set()
    while True:
        marker = _ReadMarker(written, aliases, captured)
        marker.visit(definition)
        if marker.aliases <= aliases:
            break
        aliases = marker.aliases
    return written <= declared and all(isinstance(root, Identifier) for root in roots)


def _nodes(root: Any) -> Iterator[Any]:
    """*root* and every node below it."""
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, _PRIMITIVES):
            continue
        if isinstance(node, (list, tuple)):
            stack.extend(node)
            continue
        yield node
        stack.extend(_children(node))


def _children(node: Any) -> Iterator[Any]:
    for name in _public_ast_field_names(type(node)):
        child = getattr(node, name)
        if isinstance(child, dict):
            yield from child.values()
        else:
            yield child


class _BuiltinUse:
    """What a builtin does with its arguments, read from its signature.

    A mutating builtin copies what it stores, so a builtin that returns a
    scalar keeps nothing, and one that returns a List or Map makes a new one
    from the parts of its List and Map arguments.
    """

    def __init__(self, spec: BuiltinSpec, signature: FuncType) -> None:
        returned = signature.return_type
        self.makes_new = isinstance(returned, _CONTAINER_TYPES)
        self.calls_back = signature.effect_polymorphic or any(
            isinstance(param, FuncType) for param in signature.param_types
        )
        self.borrowed = frozenset(
            index
            for index, param in enumerate(signature.param_types)
            if isinstance(returned, _SCALAR_TYPES)
            or (self.makes_new and isinstance(param, _CONTAINER_TYPES))
        )
        self.borrowed_names = frozenset(
            name
            for index, name in enumerate(spec.source_param_names)
            if index in self.borrowed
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


def _runs_no_code(node: Any) -> bool:
    """Can evaluating *node* run no function or lambda of the program?"""
    if isinstance(node, _PRIMITIVES):
        return True
    if isinstance(node, (list, tuple)):
        return all(map(_runs_no_code, node))
    if isinstance(node, (AwaitExpr, LambdaExpr, Pipeline)):
        return False
    if isinstance(node, FunctionCall):
        use = _builtin_use(_resolved_builtin(node))
        return (
            use is not None
            and not use.calls_back
            and all(_runs_no_code(arg.value) for arg in node.arguments)
        )
    return all(map(_runs_no_code, _children(node)))


def _may_be_written(expr: Expression) -> bool:
    type_ = expr._resolved_type
    return not isinstance(type_, Type) or isinstance(type_, _WRITABLE_TYPES)


class _ReadMarker:
    """One pass over a definition, marking the reads and bindings that copy."""

    def __init__(
        self, written: set[str], aliases: set[str], captured: set[str]
    ) -> None:
        self.written = written
        self.aliases = set(aliases)
        self._captured = captured
        self._unstable = written | aliases
        # Whether a ``return`` is a branch value of a match or if expression.
        self._in_expression = False

    def visit(self, node: Any, borrowed: bool = False) -> None:
        """Visit *node*, whose value is only looked at when *borrowed*."""
        if isinstance(node, _PRIMITIVES):
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                self.visit(item)
            return
        handler = _HANDLERS.get(type(node))
        if handler is not None:
            handler(self, node, borrowed)
            return
        for child in _children(node):
            self.visit(child)

    def _identifier(self, node: Identifier, borrowed: bool) -> None:
        if not borrowed and node.name in self._unstable and _may_be_written(node):
            node._reads_snapshot = True

    def _looked_at(self, node: Any, _borrowed: bool) -> None:
        """Every operand is only looked at while the node is evaluated."""
        for child in _children(node):
            if isinstance(child, list):
                for item in child:
                    self.visit(item, borrowed=True)
            else:
                self.visit(child, borrowed=True)

    def _loop(self, node: ForStatement | ListComprehension, _borrowed: bool) -> None:
        for child in _children(node):
            self.visit(child, borrowed=child is node.iterable)

    def _with(self, node: WithExpr, _borrowed: bool) -> None:
        self.visit(node.target, borrowed=True)
        self.visit(node.updates)

    def _match(self, node: MatchStatement | MatchExpr, _borrowed: bool) -> None:
        self.visit(node.scrutinee, borrowed=True)
        whole = node.scrutinee
        if isinstance(whole, Identifier) and whole.name in self._unstable:
            self.aliases.update(
                arm.pattern.name
                for arm in node.arms
                if isinstance(arm.pattern, VariablePattern)
            )
        outer = self._in_expression
        self._in_expression = outer or isinstance(node, MatchExpr)
        for arm in node.arms:
            self._arm(arm)
        self._in_expression = outer

    def _arm(self, arm: MatchArm) -> None:
        self.visit(arm.guard, borrowed=True)
        self.visit(arm.body)

    def _return(self, node: ReturnStatement, _borrowed: bool) -> None:
        # The variable is gone once its function returns.
        value = node.value
        ends = (
            not self._in_expression
            and isinstance(value, Identifier)
            and value.name not in self._captured
            and value.name not in self.aliases
        )
        self.visit(value, borrowed=ends)

    def _call(self, node: FunctionCall, _borrowed: bool) -> None:
        self.visit(node.function, borrowed=True)
        use = _builtin_use(_resolved_builtin(node))
        named = False
        for index, argument in enumerate(node.arguments):
            named = named or argument.name is not None
            self.visit(
                argument.value,
                borrowed=use is not None
                and (
                    argument.name in use.borrowed_names
                    if named
                    else index in use.borrowed
                )
                and self._stays_put(argument.value, use, node.arguments),
            )

    def _stays_put(self, value: Expression, use: _BuiltinUse, others: Any) -> bool:
        """Can no code write the variable *value* reads before the call ends?"""
        return (
            not isinstance(value, Identifier)
            or value.name not in self._captured
            or (not use.calls_back and _runs_no_code(others))
        )

    def _pipeline(self, node: Pipeline, _borrowed: bool) -> None:
        first = node.stages[0]
        call = first._call
        use = _builtin_use(
            _stage_builtin(first) if call is None else _resolved_builtin(call)
        )
        filled = _stage_placeholders(first) or frozenset({0})
        self.visit(
            node.initial,
            borrowed=use is not None
            and call is None
            and filled <= use.borrowed
            and self._stays_put(node.initial, use, first.arguments),
        )
        for stage in node.stages:
            if stage._call is not None:
                self.visit(stage._call)
            else:
                self.visit(stage.function, borrowed=True)
                self.visit(stage.arguments)

    def _placeholder(self, _node: PlaceholderExpr, _borrowed: bool) -> None:
        """The piped value was visited where it is written."""

    def _binding(
        self, node: LetStatement | VarStatement | AssignStatement, _borrowed: bool
    ) -> None:
        self.visit(node.value)
        name = node.target if isinstance(node, AssignStatement) else node.name
        node._owns_value = name in self.written and not self._is_new(node.value)

    def _destructure(
        self,
        node: TupleDestructureStatement | PatternDestructureStatement,
        _borrowed: bool,
    ) -> None:
        self.visit(node.value)
        names = (
            node.names
            if isinstance(node, TupleDestructureStatement)
            else pattern_bound_names(node.pattern)
        )
        node._owning_names = frozenset(names) & self.written

    def _is_new(self, value: Expression) -> bool:
        """Does *value* evaluate to an object that nothing else holds?"""
        if not _may_be_written(value) or isinstance(value, _NEW_VALUE_NODES):
            return True
        if isinstance(value, Identifier):
            return value._reads_snapshot
        if isinstance(value, FunctionCall):
            use = _builtin_use(_resolved_builtin(value))
            return use is not None and use.makes_new
        return False

    def _index_assign(self, node: IndexAssignStatement, _borrowed: bool) -> None:
        self.visit(node.target, borrowed=True)
        self.visit(node.index, borrowed=True)
        self.visit(node.value)

    def _field_assign(self, node: FieldAssignStatement, _borrowed: bool) -> None:
        self.visit(node.target, borrowed=True)
        self.visit(node.value)
        root = field_write_root(node)
        if not isinstance(root, Identifier):
            return
        runs_code = not (_runs_no_code(node.value) and _runs_no_code(node.target))
        if node.target is root:
            # Only code that captures the variable can give it another value.
            node._value_first = runs_code and root.name in self._captured
        else:
            # A value that holds the part being written would come to hold
            # itself, and code that runs for it could keep that part.
            scalar = isinstance(node.value._resolved_type, _SCALAR_TYPES)
            node._value_first = runs_code or not scalar


_HANDLERS: dict[type, Any] = {
    AssertStatement: _ReadMarker._looked_at,
    AssignStatement: _ReadMarker._binding,
    BinaryOp: _ReadMarker._looked_at,
    ExpressionStatement: _ReadMarker._looked_at,
    FieldAccess: _ReadMarker._looked_at,
    FieldAssignStatement: _ReadMarker._field_assign,
    ForStatement: _ReadMarker._loop,
    FStringExpr: _ReadMarker._looked_at,
    FunctionCall: _ReadMarker._call,
    Identifier: _ReadMarker._identifier,
    IndexAccess: _ReadMarker._looked_at,
    IndexAssignStatement: _ReadMarker._index_assign,
    LetStatement: _ReadMarker._binding,
    ListComprehension: _ReadMarker._loop,
    MatchExpr: _ReadMarker._match,
    MatchStatement: _ReadMarker._match,
    PatternDestructureStatement: _ReadMarker._destructure,
    Pipeline: _ReadMarker._pipeline,
    PlaceholderExpr: _ReadMarker._placeholder,
    ReturnStatement: _ReadMarker._return,
    TupleDestructureStatement: _ReadMarker._destructure,
    UnaryOp: _ReadMarker._looked_at,
    VarStatement: _ReadMarker._binding,
    WithExpr: _ReadMarker._with,
}
