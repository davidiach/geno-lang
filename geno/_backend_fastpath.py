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
    UnitType,
    VecType,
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


def _can_hold_nan(type_: Type | None) -> bool:
    """Whether a value of *type_* may contain a nan; so may an unknown type."""
    if isinstance(type_, (BoolType, BytesType, IntType, StringType, UnitType)):
        return False
    if isinstance(type_, (ArrayType, ListType, SetType, VecType)):
        return _can_hold_nan(type_.element_type)
    if isinstance(type_, OptionType):
        return _can_hold_nan(type_.value_type)
    if isinstance(type_, ResultType):
        return _can_hold_nan(type_.ok_type) or _can_hold_nan(type_.err_type)
    if isinstance(type_, (MapType, MutableMapType)):
        return _can_hold_nan(type_.key_type) or _can_hold_nan(type_.value_type)
    if isinstance(type_, TupleType):
        return any(_can_hold_nan(element) for element in type_.element_types)
    return True


def needs_structural_equality(expr: Expression) -> bool:
    """Whether ``==`` on *expr* needs ``_geno_equal`` in compiled Python.

    Python's own ``==`` compares a Float as Geno does, but not a collection
    or record that holds a nan.
    """
    if isinstance(expr, ConstructorCall) and not (
        expr.arguments or expr.argument_order
    ):
        return False  # `color == Red`: a constructor without fields
    resolved_type = getattr(expr, "_resolved_type", None)
    return not isinstance(resolved_type, FloatType) and _can_hold_nan(resolved_type)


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
