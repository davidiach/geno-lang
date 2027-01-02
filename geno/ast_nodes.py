"""
Geno Abstract Syntax Tree
=========================

Defines all AST node types for the Geno language.
Uses dataclasses for clean, immutable node definitions.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from dataclasses import fields as _dc_fields
from typing import Any, Union, cast

from .tokens import SourceLocation

# =============================================================================
# Base Classes
# =============================================================================

_PUBLIC_FIELD_NAMES_CACHE: dict[type, tuple[str, ...]] = {}


def _public_ast_field_names(cls: type) -> tuple[str, ...]:
    """Cached tuple of public, non-location dataclass field names for *cls*."""
    names = _PUBLIC_FIELD_NAMES_CACHE.get(cls)
    if names is None:
        dc_fields = getattr(cls, "__dataclass_fields__", None)
        if dc_fields is None:
            names = ()
        else:
            names = tuple(
                f.name
                for f in _dc_fields(cls)
                if f.name != "location" and not f.name.startswith("_")
            )
        _PUBLIC_FIELD_NAMES_CACHE[cls] = names
    return names


@dataclass
class ASTNode:
    """Base class for all AST nodes.

    Deliberately avoids ``abc.ABC`` so ``isinstance`` checks across the
    parser, typechecker, linter and compilers take CPython's fast C path
    instead of ``ABCMeta.__instancecheck__``.
    """

    location: SourceLocation
    # Where the name the node declares, binds or assigns is written, when that
    # is not ``location``: `let x` is located at its `let`. Like the other
    # name locations below, the parser sets it for the editor's rename.
    _name_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cast(Any, cls).__abstractmethods__ = (
            frozenset({"accept"}) if cls.accept is ASTNode.accept else frozenset()
        )

    @abstractmethod
    def accept(self, visitor: "ASTVisitor") -> Any:
        """Accept a visitor for tree traversal."""
        raise NotImplementedError(f"{type(self).__name__}.accept() is not implemented")


cast(Any, ASTNode).__abstractmethods__ = frozenset({"accept"})


# ``Expression._float_promotion`` before the typechecker has looked at it.
FLOAT_PROMOTION_UNKNOWN: Any = object()


@dataclass
class Expression(ASTNode):
    """Base class for all expressions."""

    # Set by the typechecker; used by the compiler for optimization decisions.
    _resolved_type: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _expected_runtime_type: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # The type that the place of this expression expects, set before it is
    # checked: `fn(x) -> x * 2` takes its parameter types from it, and a generic
    # call what its arguments leave open.
    _context_type: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _resolved_builtin_name: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Float positions where this value may hold an Int (#137); see
    # ``geno.float_promotion.promotion_shape``.
    _float_promotion: Any = field(
        default=FLOAT_PROMOTION_UNKNOWN, init=False, repr=False, compare=False
    )
    # Generic functions (proposal 0004). On a name that refers to a generic
    # function: ``_generic_target`` is its ``GenericSignature``,
    # ``_generic_instance`` the ``GenericInstance`` its context chose, and
    # ``_generic_callee`` marks the name as the callee of a call.
    _generic_target: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _generic_instance: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _generic_callee: bool = field(default=False, init=False, repr=False, compare=False)


@dataclass
class Statement(ASTNode):
    """Base class for all statements."""

    # Set by the typechecker when a runtime boundary needs a known expected type.
    _expected_runtime_type: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _resolved_builtin_name: str | None = field(
        default=None, init=False, repr=False, compare=False
    )


@dataclass
class Definition(ASTNode):
    """Base class for top-level definitions."""

    pass


# =============================================================================
# Type Annotations
# =============================================================================


@dataclass
class TypeAnnotation(ASTNode):
    """Base class for type annotations."""

    pass


@dataclass
class SimpleType(TypeAnnotation):
    """
    A simple type name, possibly with type parameters.
    Examples: Int, String, List[Int], Map[String, Int]
    """

    name: str
    type_params: list["TypeAnnotation"] = field(default_factory=list)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_simple_type(self)

    def __str__(self) -> str:
        if self.type_params:
            params = ", ".join(str(p) for p in self.type_params)
            return f"{self.name}[{params}]"
        return self.name


@dataclass
class FunctionType(TypeAnnotation):
    """
    A function type.
    Example: (Int, Int) -> Int
    Example with effects: (Int, Int) -> Int with fs
    """

    param_types: list[TypeAnnotation]
    return_type: TypeAnnotation
    effects: list[str] = field(default_factory=list)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_function_type(self)

    def __str__(self) -> str:
        params = ", ".join(str(p) for p in self.param_types)
        base = f"({params}) -> {self.return_type}"
        if self.effects:
            return f"{base} with {', '.join(sorted(self.effects))}"
        return base


@dataclass
class InferredType(TypeAnnotation):
    """A type the source leaves out for inference to fill in.

    Stands where a lambda parameter, `for` variable, comprehension variable or
    destructuring `let` omits its annotation: `fn(x) -> x * 2`,
    `for x in xs do`, `let (a, b) = pair`.
    """

    # The type the checker inferred, once it has.
    _inferred: Any | None = field(default=None, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_inferred_type(self)

    def __str__(self) -> str:
        return "_"


# =============================================================================
# Expressions
# =============================================================================


@dataclass
class IntegerLiteral(Expression):
    """Integer literal: 42"""

    value: int

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_integer_literal(self)


@dataclass
class FloatLiteral(Expression):
    """Float literal: 3.14"""

    value: float

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_float_literal(self)


@dataclass
class StringLiteral(Expression):
    """String literal: "hello" """

    value: str

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_string_literal(self)


@dataclass
class FStringExpr(Expression):
    """F-string interpolation: f"Hello {name}, age {age}" """

    parts: list[Union[str, Expression]]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_fstring_expr(self)


@dataclass
class BooleanLiteral(Expression):
    """Boolean literal: true, false"""

    value: bool

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_boolean_literal(self)


@dataclass
class Identifier(Expression):
    """Variable or function reference: x, foo"""

    name: str
    # Set on the value of a shorthand `name:`: just past its colon, where a fix
    # writes another value. The name itself is the label, which stays.
    _shorthand_end: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Set by the typechecker on the callee it chose for a method call or an
    # overloaded free call, and on a function value that it chose by its type:
    # the top-level function or builtin of this name, whatever local binding the
    # name has here (spec 7.5.1).
    _global_callee: bool = field(default=False, init=False, repr=False, compare=False)
    # Set with ``_global_callee`` where the callee is the builtin and the
    # program has a function, constant or trait method of the same name.
    _builtin_callee: bool = field(default=False, init=False, repr=False, compare=False)
    # The name that the program writes for a function value, where ``name`` is the
    # builtin that the typechecker chose for it: `length` can be `map_size`.
    _written_name: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Set by the typechecker on a callee, or a function value, that names a trait
    # method: the trait whose implementation the call runs. Two traits of a
    # module may declare methods of one name.
    _trait: str | None = field(default=None, init=False, repr=False, compare=False)
    # With ``_trait``: the type parameter the receiver has, if it has one.
    _trait_parameter: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # How the result of a trait method called through a bound is widened: the
    # impl it runs can return an ``Int`` for the trait's ``Float`` (#137).
    _trait_result_promotion: Any = field(
        default=None, init=False, repr=False, compare=False
    )
    # Set by ``geno.written_variables``: this read keeps a value that the
    # variable may later change in place, so it takes a copy.
    _reads_snapshot: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_identifier(self)


@dataclass
class TypeIdentifier(Expression):
    """Type or constructor reference: Int, Some, None"""

    name: str
    # Set by the type checker, as for a ``ConstructorCall``.
    _constructor_scope: str = field(default="", init=False, compare=False, repr=False)
    _resolved_constructor: str | None = field(
        default=None, init=False, compare=False, repr=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_type_identifier(self)


@dataclass
class ListLiteral(Expression):
    """List literal: [1, 2, 3]"""

    elements: list[Expression]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_list_literal(self)


@dataclass
class MapEntry:
    """One `key: value` entry of a map literal."""

    key: Expression
    value: Expression


@dataclass
class MapLiteral(Expression):
    """Map literal: {"a": 1, "b": 2}, or {} for an empty map."""

    entries: list[MapEntry]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_map_literal(self)


@dataclass
class ListComprehension(Expression):
    """List comprehension: [expr for var: Type in iterable if cond]"""

    element_expr: Expression
    variable: str
    var_type: TypeAnnotation
    iterable: Expression
    condition: Expression | None = None

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_list_comprehension(self)


@dataclass
class AwaitExpr(Expression):
    """await expr — await an async value"""

    expr: Expression
    # Where ``expr`` starts, which the location of an operator may not be.
    _operand_start: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_await_expr(self)


# The operator of a slice, `xs[a:b]`. No source operator is spelled this way.
SLICE_OPERATOR = "[:]"
# The operator of an f-string interpolation with a format spec, `{x:.2f}`:
# the value on the left, the spec's text as a string literal on the right.
FORMAT_OPERATOR = "{:}"
_COMPARISONS = frozenset({"==", "!=", "<", ">", "<=", ">=", "in"})


def slice_bounds(expr: "BinaryOp") -> tuple["Expression | None", "Expression | None"]:
    """The start and stop of a slice, ``None`` for a bound that was left out."""
    start, stop = cast("TupleExpr", expr.right).elements

    def bound(element: "Expression") -> "Expression | None":
        if isinstance(element, TupleExpr) and not element.elements:
            return None
        return element

    return bound(start), bound(stop)


@dataclass
class BinaryOp(Expression):
    """Binary operation: a + b, x and y

    A slice ``xs[a:b]`` is the operator ``SLICE_OPERATOR`` with ``xs`` on the
    left and the two-element tuple of its bounds on the right; a bound that
    was left out is the empty tuple. An f-string interpolation with a format
    spec is ``FORMAT_OPERATOR``, the value and then the spec's text.
    """

    operator: str
    left: Expression
    right: Expression
    # Set by the parser on `"-" * 30` and `[0] * n`: the fixes for the error
    # that the product of a literal string or list is.
    _repetition_fix: tuple[Any, ...] = field(
        default=(), init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_binary_op(self)


@dataclass
class UnaryOp(Expression):
    """Unary operation: -x, not y"""

    operator: str
    operand: Expression
    # Set by the parser on the second `-` of `i--` at the end of a line, where
    # the operand is on the next one: the message, location and fixes for an
    # error that reading causes.
    _decrement: Any = field(default=None, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_unary_op(self)


@dataclass
class CallArg:
    """A function call argument, optionally named."""

    value: Expression
    name: str | None = None  # None for positional args
    # Where the argument's text starts, for fixes that insert before it. The
    # value's location is past a leading `-`, `~`, `not`, `(` or f-string `f`.
    _start: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _name_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )


@dataclass
class FunctionCall(Expression):
    """Function call: f(x, y), foo(a: 1, b: 2)"""

    function: Expression
    arguments: list[CallArg]
    # The type in `json_decode[User](text)` (proposal 0021). When brackets can
    # also be an index, `function` keeps that reading until the name resolves.
    _type_argument: TypeAnnotation | None = field(default=None, init=False, repr=False)
    _resolved_builtin_name: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Set when the typechecker rewrote `receiver.name(args)` into this call:
    # the method name as written, for diagnostics.
    _method_call: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Where the text of the call starts, and its closing parenthesis.
    _start: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _close: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Set by the parser on Python's `", ".join(xs)`: the fix for the error that
    # it is.
    _rewrite_fix: tuple[Any, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    # Set by the typechecker on a call of `json_decode`, `json_encode` or
    # `json_encode_pretty`: the `JsonCodec` of the type it works on.
    _json_codec: Any = field(default=None, init=False, repr=False, compare=False)
    # The checker's working state for such a call: the type a `json_decode`
    # produces once its context names it, and a `json_encode` call's value.
    _json_target: Any = field(default=None, init=False, repr=False, compare=False)
    _json_value: Any = field(default=None, init=False, repr=False, compare=False)
    # The checker's record of a call of a generic function (``GenericCall``).
    _generic_call: Any = field(default=None, init=False, repr=False, compare=False)
    # Set by the interpreter when it loads the enclosing function: this is a
    # self tail call (geno/tail_calls.py), run without a new frame.
    _self_tail_call: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_function_call(self)


@dataclass
class IndexAccess(Expression):
    """Index access: arr[0]"""

    target: Expression
    index: Expression

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_index_access(self)


@dataclass
class FieldAccess(Expression):
    """Field access: obj.field"""

    target: Expression
    field_name: str
    # Where the field name itself is written; ``location`` is the target's.
    name_location: SourceLocation | None = field(
        default=None, repr=False, compare=False
    )
    # Set once "Type X has no method 'name'" is reported for `x.name(...)`, so
    # a later pass over the same call does not report it again as a field.
    _method_error_reported: bool = field(
        default=False, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_field_access(self)


@dataclass
class Pipeline(Expression):
    """Pipeline expression: x |> f |> g"""

    initial: Expression
    stages: list["PipelineStage"]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_pipeline(self)


@dataclass
class PipelineStage:
    """A single stage in a pipeline."""

    function: Expression
    arguments: list[Expression]  # May contain PlaceholderExpr
    location: SourceLocation
    # Parameter names for ``x |> f(_, factor: 7)`` (None per positional
    # argument); None when every argument is positional.
    argument_names: list[str | None] | None = None
    # Where each entry of ``argument_names`` is written.
    _argument_name_locations: tuple[SourceLocation | None, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    # The stage as the call it means, when its function and arguments alone do
    # not say it: with named arguments, or for a builtin whose calls the
    # checker checks by their own rules, as `range(n)`.
    _call: FunctionCall | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # How the piped value is widened for each parameter that takes it, by the
    # parameter's index, as ``Expression._float_promotion`` is for an argument.
    _piped_promotions: dict[int, Any] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # The type of the trait method the stage calls, for its receiver's type.
    _trait_method_type: Any = field(default=None, init=False, repr=False, compare=False)
    # The types of the piped value it takes and of the value it returns.
    _piped_type: Any = field(default=None, init=False, repr=False, compare=False)
    _resolved_type: Any = field(default=None, init=False, repr=False, compare=False)
    # The checker's record of a stage that calls a generic function, as
    # ``FunctionCall._generic_call`` is of a call.
    _generic_call: Any = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.argument_names is not None:
            self._call = self.as_call()

    def as_call(self) -> FunctionCall:
        """The call the stage means: `x |> f(_, a)` is `f(x, a)`.

        A PlaceholderExpr stands for the piped value, which is the first
        argument when the stage writes none.
        """
        names = self.argument_names or [None] * len(self.arguments)
        arguments = [CallArg(*written) for written in zip(self.arguments, names)]
        for argument, location in zip(arguments, self._argument_name_locations):
            argument._name_location = location
        if not any(isinstance(value, PlaceholderExpr) for value in self.arguments):
            arguments.insert(0, CallArg(PlaceholderExpr(location=self.location)))
        return FunctionCall(
            location=self.location, function=self.function, arguments=arguments
        )


@dataclass
class PlaceholderExpr(Expression):
    """Placeholder _ in pipeline stages."""

    # Set by the typechecker in a stage's ``_call``: the type of the piped
    # value, and the expression it is written as. Only the first stage has
    # one; a later stage takes what the stage before it, ``_piped_stage``,
    # returns.
    _piped_type: Any = field(default=None, init=False, repr=False, compare=False)
    _piped_value: Expression | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _piped_stage: PipelineStage | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_placeholder(self)


@dataclass
class LambdaExpr(Expression):
    """Anonymous function.

    Expression form: fn(x: Int) -> x + 1
    Block form:      fn(a: Int, b: Int) do ... end fn
    """

    params: list["Parameter"]
    return_type: TypeAnnotation | None
    body: Expression | None = None
    block_body: list["Statement"] | None = None
    # Set by the typechecker when a `?` in the body can return from the lambda.
    _propagates: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_lambda(self)


@dataclass(frozen=True)
class UnreachableArm:
    """An arm of a match that no value reaches, and the arm in its way."""

    location: SourceLocation
    # Only this alternative of the arm: another one still matches.
    alternative: bool
    # The earlier arm that matches all this one does; None for several.
    covered_by: "MatchArm | None"
    # The names of ``covered_by`` that read as something else in scope: each
    # with the constructor it spells in another case, or None for a variable.
    misread: tuple[tuple["VariablePattern", str | None], ...] = ()


@dataclass(frozen=True)
class NextArm:
    """Where a match takes another arm, and what goes around its text."""

    location: SourceLocation
    before: str
    after: str


@dataclass
class MatchExpr(Expression):
    """
    Match expression (when used as expression).
    match x with | Some(v) -> v | None -> 0 end match
    """

    scrutinee: Expression
    arms: list["MatchArm"]
    # Written as `if c then a else b end if`: a match on the Bool `c`.
    from_if: bool = field(default=False, compare=False)
    # Written as `if let PATTERN = x then a else b end if`.
    from_if_let: bool = field(default=False, compare=False)
    # Set by the typechecker, for the warnings of ``typed_lints``.
    _unreachable_arms: tuple[UnreachableArm, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    _next_arm: NextArm | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_match_expr(self)


@dataclass
class ConstructorCall(Expression):
    """Constructor call: Some(5), Cons(1, Nil), Point(x: 1, y: 2)"""

    constructor: str
    arguments: list[Expression]
    # Field names for ``Point(x: 1, y: 2)`` (None per positional argument);
    # None when every argument is positional.
    argument_names: list[str | None] | None = None
    # Set by the type checker for a call with named arguments or omitted
    # defaulted fields: for each field in declaration order, the source index
    # of its argument, or -1 when omitted and filled from the field's default.
    argument_order: list[int] | None = field(default=None, compare=False, repr=False)
    # Where each entry of ``argument_names`` is written.
    _argument_name_locations: tuple[SourceLocation | None, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    # Set by the type checker: the defining type's constructor scope (e.g.
    # ".Config" or "Models.Config") and field names in declaration order, used
    # to look up field default factories.
    _constructor_scope: str = field(default="", init=False, compare=False, repr=False)
    _constructor_field_names: tuple[str, ...] = field(
        default=(), init=False, compare=False, repr=False
    )
    _resolved_constructor: str | None = field(
        default=None, init=False, compare=False, repr=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_constructor_call(self)


@dataclass
class TupleExpr(Expression):
    """Tuple expression: (1, "hello", true)"""

    elements: list[Expression]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_tuple_expr(self)


@dataclass
class TypedHole(Expression):
    """Typed hole: ?name: Type where constraint"""

    name: str
    hole_type: TypeAnnotation
    constraint: Expression | None = None

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_typed_hole(self)


@dataclass
class PropagateExpr(Expression):
    """Propagation operator: expr?

    Unwraps Option/Result values, early-returning on None/Err.
    """

    operand: Expression
    # How an ``Err`` this returns early is widened for the return type.
    _propagated_promotion: Any = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_propagate_expr(self)


@dataclass
class WithExpr(Expression):
    """Functional record update: expr with (field1: val1, field2: val2)"""

    target: Expression
    updates: list[tuple[str, Expression]]  # [(field_name, new_value)]
    # Where each updated field's name is written.
    _field_name_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_with_expr(self)


# =============================================================================
# Patterns (for pattern matching)
# =============================================================================


@dataclass
class Pattern(ASTNode):
    """Base class for patterns."""

    pass


@dataclass
class WildcardPattern(Pattern):
    """Wildcard pattern: _"""

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_wildcard_pattern(self)


@dataclass
class VariablePattern(Pattern):
    """Variable binding pattern: x"""

    name: str

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_variable_pattern(self)


@dataclass
class ConstructorPattern(Pattern):
    """Constructor pattern: Some(x), Cons(h, t)

    A pattern written with field names, ``Cfg(port: p, ..)``, carries them in
    ``field_names``, one per subpattern, and ``ignores_rest`` for its ``..``.
    The type checker, which knows the constructor's fields, rewrites it to
    the positional form and clears both, so every later pass sees one shape.
    """

    constructor: str
    subpatterns: list[Pattern]
    field_names: list[str] | None = field(default=None, compare=False)
    ignores_rest: bool = field(default=False, compare=False)
    # Where each entry of ``field_names`` is written.
    _field_name_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    _resolved_constructor: str | None = field(
        default=None, init=False, compare=False, repr=False
    )
    _constructor_field_names: tuple[str, ...] = field(
        default=(), init=False, compare=False, repr=False
    )
    # The module does not import the constructor: its name is unbound here, or
    # means another type's constructor. The scrutinee's type tells which it is.
    _constructor_not_in_scope: bool = field(
        default=False, init=False, compare=False, repr=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_constructor_pattern(self)


@dataclass
class LiteralPattern(Pattern):
    """Literal pattern: 0, "hello", true"""

    value: Union[int, float, str, bool]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_literal_pattern(self)


@dataclass
class ListPattern(Pattern):
    """List pattern: [], [x], [x, y, z]"""

    elements: list[Pattern]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_list_pattern(self)


@dataclass
class TuplePattern(Pattern):
    """Tuple pattern: (a, b), (x, _, z)"""

    elements: list[Pattern]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_tuple_pattern(self)


@dataclass
class RestPattern(Pattern):
    """Rest/spread pattern in list matching: ...rest or ..."""

    name: str | None = None  # None for anonymous ..., "rest" for ...rest

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_rest_pattern(self)


# =============================================================================
# Statements
# =============================================================================


@dataclass
class LetStatement(Statement):
    """Immutable binding: let x: Int = 5  or  let x = 5 (inferred)"""

    name: str
    type_annotation: TypeAnnotation | None
    value: Expression
    # Set by ``geno.written_variables``: the variable is written in place, so
    # it must not share the value it is given.
    _owns_value: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_let_statement(self)


@dataclass
class VarStatement(Statement):
    """Mutable binding: var x: Int = 5  or  var x = 5 (inferred)"""

    name: str
    type_annotation: TypeAnnotation | None
    value: Expression
    # Set by ``geno.written_variables``: the variable is written in place, so
    # it must not share the value it is given.
    _owns_value: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_var_statement(self)


@dataclass
class TupleDestructureStatement(Statement):
    """Tuple destructuring: let (x, y): (Int, Int) = expr"""

    names: list[str]
    type_annotation: TypeAnnotation
    value: Expression
    mutable: bool
    # Where each of ``names`` is written.
    _name_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    # The names that own their part, as ``VarStatement._owns_value``.
    _owning_names: frozenset[str] = field(
        default=frozenset(), init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_tuple_destructure(self)


@dataclass
class PatternDestructureStatement(Statement):
    """Irrefutable constructor/record destructuring: let Config(host, port) = expr"""

    pattern: ConstructorPattern
    type_annotation: TypeAnnotation
    value: Expression
    mutable: bool = False
    # The names that own their part, as ``VarStatement._owns_value``.
    _owning_names: frozenset[str] = field(
        default=frozenset(), init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_pattern_destructure(self)


@dataclass
class AssignStatement(Statement):
    """Assignment: x = 10"""

    target: str
    value: Expression
    # Set by ``geno.written_variables``: the variable is written in place, so
    # it must not share the value it is given.
    _owns_value: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_assign_statement(self)


@dataclass
class IndexAssignStatement(Statement):
    """Index assignment: arr[i] = value"""

    target: Expression
    index: Expression
    value: Expression

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_index_assign_statement(self)


@dataclass
class FieldAssignStatement(Statement):
    """Field assignment: obj.field = value"""

    target: Expression
    field_name: str
    value: Expression
    # Set by ``geno.written_variables``: the value could keep a part on the path
    # to the field, so evaluate it before those parts are replaced by copies.
    _value_first: bool = field(default=False, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_field_assign_statement(self)


@dataclass
class IfStatement(Statement):
    """Conditional: if cond then ... else ... end if"""

    condition: Expression
    then_body: list[Statement]
    else_body: list[Statement]
    label: str | None = None  # Optional closing label

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_if_statement(self)


def else_if_chain(stmt: IfStatement) -> list[IfStatement]:
    """*stmt* and the ``else if`` statements after it, in order.

    The last one holds the final ``else`` body. Each pass walks a chain in a
    loop, so that its length costs no call depth; an ``else`` that holds only
    an ``if`` binds no name, so the whole chain can share one scope.
    """
    chain = [stmt]
    while len(stmt.else_body) == 1 and isinstance(stmt.else_body[0], IfStatement):
        stmt = stmt.else_body[0]
        chain.append(stmt)
    return chain


@dataclass
class WhileStatement(Statement):
    """While loop: while cond do ... end while"""

    condition: Expression
    body: list[Statement]
    label: str | None = None

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_while_statement(self)


@dataclass
class ForStatement(Statement):
    """For loop: for x: T in items do ... end for"""

    variable: str
    var_type: TypeAnnotation
    iterable: Expression
    body: list[Statement]
    label: str | None = None

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_for_statement(self)


@dataclass
class MatchArm:
    """A single arm in a match expression/statement."""

    pattern: Pattern
    body: list[Statement]
    location: SourceLocation
    guard: Expression | None = None


@dataclass
class MatchStatement(Statement):
    """Match statement: match x with | ... end match"""

    scrutinee: Expression
    arms: list[MatchArm]
    label: str | None = None
    # Set by the parser for `if let PATTERN = x then ... end if`.
    _from_if_let: bool = field(default=False, init=False, repr=False, compare=False)
    # Set by the typechecker, for the warnings of ``typed_lints``.
    _unreachable_arms: tuple[UnreachableArm, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    _next_arm: NextArm | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_match_statement(self)


@dataclass
class ReturnStatement(Statement):
    """Return statement: return x"""

    value: Expression

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_return_statement(self)


@dataclass
class BreakStatement(Statement):
    """Break statement: break"""

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_break_statement(self)


@dataclass
class ContinueStatement(Statement):
    """Continue statement: continue"""

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_continue_statement(self)


@dataclass(frozen=True)
class UnusedValue:
    """What the scope of an expression statement says about the value it drops."""

    # The variable or field the value looks meant for: `xs` in `xs.append(1)`.
    place: Expression | None
    assignable: bool  # a `var`, or a field of one, so it can take the value
    captured: bool  # by the lambda that the statement is in
    declared_by_let: bool
    returnable: bool  # the enclosing function returns this type
    propagates: bool  # `?` may pass the error of this Result on


@dataclass
class ExpressionStatement(Statement):
    """Expression as statement: f(x)"""

    expression: Expression
    # Set by the type checker when the expression has type Never, as in
    # `panic("...")`: control does not continue past the statement.
    _diverges: bool = field(default=False, init=False, repr=False, compare=False)
    # Set by the typechecker when the expression has a value, for the warnings
    # of ``typed_lints``.
    _unused: UnusedValue | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_expression_statement(self)


@dataclass
class AssertStatement(Statement):
    """Assert statement inside test blocks: assert expr, assert a == b

    ``source_text`` is as for ``RequiresClause``.
    """

    expression: Expression
    source_text: str | None = field(default=None, repr=False, compare=False)

    def comparison(self) -> tuple[BinaryOp | None, bool]:
        """The comparison this asserts, if it is one, and whether it is negated."""
        asserted, negated = self.expression, False
        while isinstance(asserted, UnaryOp) and asserted.operator == "not":
            asserted, negated = asserted.operand, not negated
        if isinstance(asserted, BinaryOp) and asserted.operator in _COMPARISONS:
            return asserted, negated
        return None, False

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_assert_statement(self)


# =============================================================================
# Specifications
# =============================================================================


@dataclass
class RequiresClause(ASTNode):
    """Precondition: requires P

    ``source_text`` is the clause's condition as written (comments removed,
    line breaks collapsed, capped; see ``parser_base.contract_clause_text``),
    captured at parse time for runtime contract-failure messages (proposal
    0018). It takes no part in equality, so ``geno fmt``'s round-trip check
    stays blind to spacing.
    """

    condition: Expression
    source_text: str | None = field(default=None, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_requires_clause(self)


@dataclass
class EnsuresClause(ASTNode):
    """Postcondition: ensures Q

    ``source_text`` is as for ``RequiresClause``.
    """

    condition: Expression
    source_text: str | None = field(default=None, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_ensures_clause(self)


@dataclass
class ExampleClause(ASTNode):
    """Example: ``example input -> output`` or ``example input panics "m"``.

    ``output_expr`` is ``None`` for a panics example (0.7 draft, proposal
    0017): the call must end in a panic, whose message contains
    ``panic_message`` (ignoring case) when one is given.  The locations are
    for diagnostics and fixes only, so they take no part in equality.
    """

    input_expr: Expression
    output_expr: Expression | None
    panic_message: str | None = None
    # The `->` token, the first token of the expectation (the expected value,
    # or the word `panics`), and the clause's last token.
    arrow_location: SourceLocation | None = field(
        default=None, repr=False, compare=False
    )
    expectation_location: SourceLocation | None = field(
        default=None, repr=False, compare=False
    )
    end_location: SourceLocation | None = field(default=None, repr=False, compare=False)
    # Just after the code before the `->` (the last input, or `example` in the
    # bare-arrow form), when it shares the arrow's line and the parser had
    # the source text; a fix that removes the arrow starts here, so it leaves
    # exactly one space whatever spacing surrounded the arrow.
    inputs_end_location: SourceLocation | None = field(
        default=None, repr=False, compare=False
    )
    # Set by the typechecker on an example of a generic function: the
    # ``GenericInstance`` its inputs choose, as a call with them would.
    _generic_instance: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )

    @property
    def expects_panic(self) -> bool:
        """Whether this example states that the call panics."""
        return self.output_expr is None

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_example_clause(self)


@dataclass
class SpecBlock:
    """Collection of specification clauses."""

    requires: list[RequiresClause] = field(default_factory=list)
    ensures: list[EnsuresClause] = field(default_factory=list)
    examples: list[ExampleClause] = field(default_factory=list)


# =============================================================================
# Definitions
# =============================================================================


@dataclass
class Parameter:
    """Function parameter: x: Int or x: Int = default_value"""

    name: str
    param_type: TypeAnnotation
    location: SourceLocation
    default_value: Expression | None = None
    # The checked type, with aliases resolved, for closure-call conversion.
    _resolved_type: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )


@dataclass
class FunctionDef(Definition):
    """
    Function definition:
    func name(params) -> ReturnType
        specs
        body
    end func name
    """

    name: str
    params: list[Parameter]
    return_type: TypeAnnotation
    specs: SpecBlock
    body: list[Statement]
    closing_name: str | None = None  # For verification
    is_async: bool = False
    untested_reason: str | None = None  # @untested("reason") annotation
    no_example: bool = False  # @no_example annotation
    exported: bool = False  # True when declared with `export func`
    effects: list[str] = field(default_factory=list)  # Effect annotations: with fs, io
    type_params: list[str] = field(default_factory=list)  # func name[T, U](...)
    # Declared bounds per type parameter: func name[T: Ord + Hash](...)
    type_param_bounds: dict[str, list[str]] = field(default_factory=dict)
    # An ``extern func`` (proposal 0025): its host bindings by target
    # (``"python"``, ``"js"``) in source order. ``None`` for a Geno function;
    # an extern has no body.
    extern_bindings: dict[str, str] | None = None
    # Set by the checker on an extern: the shapes its arguments and result
    # cross the host boundary with (``geno/extern.py``).
    _extern_shapes: Any = field(default=None, init=False, repr=False, compare=False)
    # Set by the parser: where the ``with`` effect list ends, so a diagnostic
    # can add an effect to it.
    _effects_end: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Where the name after ``end func`` is written.
    _closing_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _type_param_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    # As ``type_param_bounds``, with where each bound is written.
    _bound_locations: dict[str, list[SourceLocation]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_function_def(self)

    @property
    def is_extern(self) -> bool:
        return self.extern_bindings is not None


@dataclass
class ImportItem:
    """One item in a selective import: ``name`` or ``name as alias``."""

    name: str
    alias: str | None = None
    location: SourceLocation | None = None
    _alias_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )

    @property
    def local_name(self) -> str:
        """The name bound in the importing (or re-exporting) module."""
        return self.alias if self.alias is not None else self.name


@dataclass
class ImportStatement(Definition):
    """Import statement:
    - ``import ModuleName``
    - ``import ModuleName as Alias``
    - ``import ModuleName (a, b as c)``
    - ``export import ModuleName`` / ``export import ModuleName (a, b as c)``
    """

    module_name: str
    alias: str | None = None  # import Foo as Bar → alias="Bar"
    items: list[ImportItem] | None = None  # import Foo (a, b as c)
    exported: bool = False  # export import Foo ...
    _alias_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # The module as the source names it, where ``module_name`` is the name that
    # the project gives it (``dependency_graph._rewrite_dependency_imports``).
    _source_name: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _end_line: int | None = field(default=None, init=False, repr=False, compare=False)

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_import_statement(self)


_NON_CONSTANT_FORMS: dict[str, str] = {
    "Identifier": "a reference to another binding",
    "TypeIdentifier": "a reference to another binding",
    "FunctionCall": "a function call",
    "ConstructorCall": "a constructor call",
    "FStringExpr": "an interpolated string",
    "ListComprehension": "a list comprehension",
    "BinaryOp": "an operator expression",
    "UnaryOp": "an operator expression",
    "LambdaExpr": "a lambda",
    "MatchExpr": "a match expression",
    "IndexAccess": "an index access",
    "FieldAccess": "a field access",
    "Pipeline": "a pipeline",
    "AwaitExpr": "an await expression",
    "PropagateExpr": "error propagation",
    "WithExpr": "a functional update",
    "TypedHole": "a typed hole",
}


def constant_initializer_error(expr: Expression) -> str | None:
    """
    Describe why *expr* cannot initialize a module constant, or None if it can.

    Only literal forms are allowed: the scalar literals, a negated numeric
    literal, and lists or tuples of those. Anything else could observe or
    change program state, which would mean a module runs code when imported.
    """
    if isinstance(expr, (IntegerLiteral, FloatLiteral, StringLiteral, BooleanLiteral)):
        return None
    if isinstance(expr, UnaryOp):
        if expr.operator == "-" and isinstance(
            expr.operand, (IntegerLiteral, FloatLiteral)
        ):
            return None
        return _NON_CONSTANT_FORMS["UnaryOp"]
    if isinstance(expr, (ListLiteral, TupleExpr)):
        for element in expr.elements:
            error = constant_initializer_error(element)
            if error is not None:
                return error
        return None
    return _NON_CONSTANT_FORMS.get(
        type(expr).__name__, f"{type(expr).__name__} is not a literal"
    )


@dataclass
class ModuleConstant(Definition):
    """
    Module-level constant: let NAME[: Type] = <literal>

    The initializer is restricted to literal forms (see
    ``constant_initializer_error``) so the binding folds at compile time and a
    module never executes code when it is imported.
    """

    name: str
    type_annotation: TypeAnnotation | None
    value: Expression

    # Set by the typechecker so both backends and the interpreter can promote
    # an Int literal bound to a declared Float, as a local `let` does.
    _expected_runtime_type: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_module_constant(self)


@dataclass
class TypeVariant:
    """A variant in a type definition: Some(value: T)"""

    name: str
    fields: list[tuple[str, TypeAnnotation]]  # (field_name, field_type)
    location: SourceLocation
    field_defaults: dict[str, Expression] = field(default_factory=dict)
    field_json_names: dict[str, str] = field(default_factory=dict)
    json_name: str | None = None
    _name_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )
    # Where each field's name is written, in the order of ``fields``.
    _field_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )
    # The checked types of the fields, resolved in the defining module. A type
    # parameter is a TypeVar of its name.
    _field_types: tuple[Any, ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )


@dataclass
class TypeDef(Definition):
    """
    Type definition:
    type Option[T] = Some(value: T) | None
    """

    name: str
    type_params: list[str]
    variants: list[TypeVariant]
    exported: bool = False  # True when declared with `export type`
    json_rename_all: str | None = None
    json_unknown: str | None = None
    _json_constructor_scope: str = field(
        default="", init=False, repr=False, compare=False
    )
    _type_param_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_type_def(self)


@dataclass
class TypeAlias(Definition):
    """
    Type alias:
    type Coordinate = Tuple[Int, Int]
    type Predicate = (Int) -> Bool
    """

    name: str
    type_params: list[str]
    target_type: TypeAnnotation
    exported: bool = False  # True when declared with `export type`
    _type_param_locations: tuple[SourceLocation, ...] = field(
        default=(), init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_type_alias(self)


@dataclass
class TraitMethodSig:
    """A method signature inside a trait definition."""

    name: str
    params: list[Parameter]
    return_type: TypeAnnotation
    location: SourceLocation
    _name_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )


@dataclass
class TraitDef(Definition):
    """
    Trait definition:
    trait Describable
        func describe(self: Self) -> String
    end trait
    """

    name: str
    methods: list[TraitMethodSig]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_trait_def(self)


@dataclass
class ImplDef(Definition):
    """
    Impl block:
    impl Describable for Circle
        func describe(self: Circle) -> String
            ...
        end func
    end impl
    """

    trait_name: str
    target_type: str
    methods: list[FunctionDef]
    # The target type's constructors, recorded by the typechecker: a dispatch
    # tests a value's constructor, and another module may use the type's name.
    _target_constructors: tuple[str, ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _target_scope: str = field(default="", init=False, repr=False, compare=False)
    # ``_name_location`` is the trait's.
    _target_location: SourceLocation | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_impl_def(self)


# =============================================================================
# Test Block
# =============================================================================


@dataclass
class TestBlock(Definition):
    """Module-level test block: test "name" ... end test"""

    __test__ = False  # prevent pytest from collecting this dataclass

    name: str
    body: list[Statement]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_test_block(self)


# =============================================================================
# Program
# =============================================================================


@dataclass
class Program(ASTNode):
    """A complete Geno program."""

    definitions: list[Definition]

    def accept(self, visitor: "ASTVisitor") -> Any:
        return visitor.visit_program(self)


# =============================================================================
# Visitor Pattern
# =============================================================================


class ASTVisitor(ABC):
    """
    Base visitor class for AST traversal.
    Subclass and override methods to implement tree processing.
    """

    def visit(self, node: ASTNode) -> Any:
        """Generic visit method."""
        return node.accept(self)

    # Types
    def visit_simple_type(self, node: SimpleType) -> None:
        pass

    def visit_function_type(self, node: FunctionType) -> None:
        pass

    def visit_inferred_type(self, node: InferredType) -> None:
        pass

    def visit_map_literal(self, node: "MapLiteral") -> None:
        pass

    # Expressions
    def visit_integer_literal(self, node: IntegerLiteral) -> None:
        pass

    def visit_float_literal(self, node: FloatLiteral) -> None:
        pass

    def visit_string_literal(self, node: StringLiteral) -> None:
        pass

    def visit_fstring_expr(self, node: "FStringExpr") -> None:
        pass

    def visit_boolean_literal(self, node: BooleanLiteral) -> None:
        pass

    def visit_identifier(self, node: Identifier) -> None:
        pass

    def visit_type_identifier(self, node: TypeIdentifier) -> None:
        pass

    def visit_list_literal(self, node: ListLiteral) -> None:
        pass

    def visit_list_comprehension(self, node: ListComprehension) -> None:
        pass

    def visit_await_expr(self, node: AwaitExpr) -> None:
        pass

    def visit_binary_op(self, node: BinaryOp) -> None:
        pass

    def visit_unary_op(self, node: UnaryOp) -> None:
        pass

    def visit_function_call(self, node: FunctionCall) -> None:
        pass

    def visit_index_access(self, node: IndexAccess) -> None:
        pass

    def visit_field_access(self, node: FieldAccess) -> None:
        pass

    def visit_pipeline(self, node: Pipeline) -> None:
        pass

    def visit_placeholder(self, node: PlaceholderExpr) -> None:
        pass

    def visit_lambda(self, node: LambdaExpr) -> None:
        pass

    def visit_match_expr(self, node: MatchExpr) -> None:
        pass

    def visit_constructor_call(self, node: ConstructorCall) -> None:
        pass

    def visit_tuple_expr(self, node: TupleExpr) -> None:
        pass

    def visit_typed_hole(self, node: TypedHole) -> None:
        pass

    def visit_propagate_expr(self, node: "PropagateExpr") -> None:
        pass

    def visit_with_expr(self, node: "WithExpr") -> None:
        pass

    # Patterns
    def visit_wildcard_pattern(self, node: WildcardPattern) -> None:
        pass

    def visit_variable_pattern(self, node: VariablePattern) -> None:
        pass

    def visit_constructor_pattern(self, node: ConstructorPattern) -> None:
        pass

    def visit_literal_pattern(self, node: LiteralPattern) -> None:
        pass

    def visit_list_pattern(self, node: ListPattern) -> None:
        pass

    def visit_tuple_pattern(self, node: "TuplePattern") -> None:
        pass

    def visit_rest_pattern(self, node: "RestPattern") -> None:
        pass

    # Statements
    def visit_let_statement(self, node: LetStatement) -> None:
        pass

    def visit_var_statement(self, node: VarStatement) -> None:
        pass

    def visit_tuple_destructure(self, node: "TupleDestructureStatement") -> None:
        pass

    def visit_pattern_destructure(self, node: "PatternDestructureStatement") -> None:
        pass

    def visit_assign_statement(self, node: AssignStatement) -> None:
        pass

    def visit_index_assign_statement(self, node: IndexAssignStatement) -> None:
        pass

    def visit_field_assign_statement(self, node: FieldAssignStatement) -> None:
        pass

    def visit_if_statement(self, node: IfStatement) -> None:
        pass

    def visit_while_statement(self, node: WhileStatement) -> None:
        pass

    def visit_for_statement(self, node: ForStatement) -> None:
        pass

    def visit_match_statement(self, node: MatchStatement) -> None:
        pass

    def visit_return_statement(self, node: ReturnStatement) -> None:
        pass

    def visit_break_statement(self, node: "BreakStatement") -> None:
        pass

    def visit_continue_statement(self, node: "ContinueStatement") -> None:
        pass

    def visit_expression_statement(self, node: ExpressionStatement) -> None:
        pass

    # Specifications
    def visit_requires_clause(self, node: RequiresClause) -> None:
        pass

    def visit_ensures_clause(self, node: EnsuresClause) -> None:
        pass

    def visit_example_clause(self, node: ExampleClause) -> None:
        pass

    # Definitions
    def visit_function_def(self, node: FunctionDef) -> None:
        pass

    def visit_type_def(self, node: TypeDef) -> None:
        pass

    def visit_type_alias(self, node: "TypeAlias") -> None:
        pass

    def visit_import_statement(self, node: ImportStatement) -> None:
        pass

    def visit_module_constant(self, node: "ModuleConstant") -> None:
        pass

    def visit_trait_def(self, node: "TraitDef") -> None:
        pass

    def visit_impl_def(self, node: "ImplDef") -> None:
        pass

    def visit_test_block(self, node: "TestBlock") -> None:
        pass

    def visit_assert_statement(self, node: "AssertStatement") -> None:
        pass

    # Program
    def visit_program(self, node: Program) -> None:
        pass
