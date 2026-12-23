"""
Shared backend helpers for compiler builtin fast paths.
"""

from .ast_nodes import (
    BooleanLiteral,
    ConstructorCall,
    Expression,
    FloatLiteral,
    Identifier,
    IntegerLiteral,
    StringLiteral,
)
from .copy_elision import CopyElisionPlan
from .types import (
    ArrayType,
    BoolType,
    BytesType,
    FloatType,
    IntType,
    ListType,
    MapType,
    MutableMapType,
    OptionType,
    ResultType,
    SetType,
    StringType,
    TupleType,
    Type,
    TypeParam,
    TypeVar,
    UnitType,
    UserType,
    VecType,
    type_children,
)

LENGTH_FAST_PATH_BUILTIN = "length"
STRING_CHAR_AT_FAST_PATH_BUILTIN = "string_char_at"
SUBSTRING_FAST_PATH_BUILTINS = frozenset({"substring", "string_substring"})
STRING_AFFIX_FAST_PATH_BUILTINS = frozenset({"starts_with", "ends_with"})
APPEND_FAST_PATH_BUILTIN = "append"


def is_numeric_type(expr: Expression) -> bool:
    """Check if a typechecked expression has Int or Float type."""
    resolved_type = getattr(expr, "_resolved_type", None)
    return isinstance(resolved_type, (IntType, FloatType))


def is_int_type(expr: Expression) -> bool:
    """Check if a typechecked expression has Int type."""
    resolved_type = getattr(expr, "_resolved_type", None)
    return isinstance(resolved_type, IntType)


_NAN_FREE_TYPES = (BoolType, BytesType, IntType, StringType, UnitType)


def _can_hold_nan(
    type_: Type | None, plan: CopyElisionPlan, visited: set[str] | None = None
) -> bool:
    """Whether a value of *type_* may contain a nan; so may an unknown type.

    *visited* holds the user types whose fields are being looked at. A type
    parameter in a field stands for a type argument, which is checked where the
    type is used.
    """
    if isinstance(type_, _NAN_FREE_TYPES):
        return False
    if isinstance(type_, (TypeParam, TypeVar)):
        return visited is None
    if isinstance(type_, UserType):
        if any(_can_hold_nan(arg, plan, visited) for arg in type_.type_args):
            return True
        if visited is None:
            visited = set()
        if type_.name in visited:
            return False
        visited.add(type_.name)
        definitions = plan.type_defs.get(type_.name)
        if definitions is None or type_.name in plan.aliased_import_names:
            return True
        return any(
            variant._field_types is None
            or any(_can_hold_nan(each, plan, visited) for each in variant._field_types)
            for definition in definitions
            for variant in definition.variants
        )
    if isinstance(
        type_,
        (
            ArrayType,
            ListType,
            MapType,
            MutableMapType,
            OptionType,
            ResultType,
            SetType,
            TupleType,
            VecType,
        ),
    ):
        parts = type_children(type_)
        return parts is None or any(
            _can_hold_nan(part, plan, visited) for part in parts[0]
        )
    return True


def needs_structural_equality(expr: Expression, plan: CopyElisionPlan) -> bool:
    """Whether ``==`` on *expr* needs ``_geno_equal`` in compiled Python.

    Python's own ``==`` compares a Float as Geno does, but not a collection
    or record that holds a nan.
    """
    if isinstance(expr, ConstructorCall) and not (
        expr.arguments or expr.argument_order
    ):
        return False  # `color == Red`: a constructor without fields
    resolved_type = getattr(expr, "_resolved_type", None)
    return not isinstance(resolved_type, FloatType) and _can_hold_nan(
        resolved_type, plan
    )


def is_nan_free_structure(expr: Expression, plan: CopyElisionPlan) -> bool:
    """Whether *expr* is a collection or record that cannot contain a nan."""
    resolved_type = getattr(expr, "_resolved_type", None)
    return not isinstance(resolved_type, _NAN_FREE_TYPES) and not _can_hold_nan(
        resolved_type, plan
    )


def is_string_type(expr: Expression) -> bool:
    """Check if a typechecked expression has String type."""
    resolved_type = getattr(expr, "_resolved_type", None)
    return isinstance(resolved_type, StringType)


def is_list_type(expr: Expression) -> bool:
    """Check if a typechecked expression has List type."""
    resolved_type = getattr(expr, "_resolved_type", None)
    return isinstance(resolved_type, ListType)


def has_len_fast_path(expr: Expression) -> bool:
    """Check if a typechecked expression can use raw length access."""
    resolved_type = getattr(expr, "_resolved_type", None)
    return isinstance(resolved_type, (ArrayType, ListType, StringType))


def is_simple_fast_path_expr(expr: Expression) -> bool:
    """Check if reusing a compiled expression is side-effect free."""
    return isinstance(
        expr,
        (BooleanLiteral, FloatLiteral, Identifier, IntegerLiteral, StringLiteral),
    )
