"""Where an Int sits in a Float slot, and how deep (#137).

Geno accepts an ``Int`` wherever a ``Float`` is expected.  The interpreter
and compiled Python must then hold a real float, or the value prints as an
Int (``7`` instead of ``7.0``) where JS, which formats by static type, does
not.  ``float_shape`` turns an expected type into a small description of the
Float positions inside it, for both backends to promote along:

* ``"F"``: the value itself is a Float;
* ``("L", s)``: a list whose elements have shape ``s``;
* ``("O", s)``: an Option whose ``Some`` value has shape ``s``;
* ``("R", ok, err)``: a Result (either part may be ``None``);
* ``("T", (s, ...))``: a tuple, one shape (or ``None``) per element;
* ``("M", key, value)``: a map;
* ``("A", s)``: an Async whose result has shape ``s``;
* ``("C", (s, ...), result)``: a function whose arguments and result are
  promoted when it is called;
* ``("U", {constructor: ((field, s), ...)})``: a user type;
* ``("@", n)``: the user type ``n`` levels from the outermost one, inside it.

The last four need the types of both sides, so only ``promotion_shape``
makes them. ``None`` means nothing inside needs promotion.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .ast_nodes import SimpleType
from .types import (
    AsyncType,
    FloatType,
    FuncType,
    ListType,
    MapType,
    OptionType,
    ResultType,
    TupleType,
    Type,
    UserType,
)

# A user type's constructors, with the type of each field.
Variants = dict[str, list[tuple[str, Type]]]

# Type arguments can grow with every level (``type N[T] = N(n: N[List[T]])``),
# so no pair of types need repeat.
_MAX_NESTED_USER_TYPES = 16

_SHAPE_RELEVANT_TYPES: frozenset[type] = frozenset(
    {FloatType, ListType, OptionType, ResultType, MapType, TupleType, SimpleType}
)


def float_shape(expected: Any) -> Any:
    """Return the Float shape of an expected type, or ``None``."""
    cls = type(expected)
    if cls not in _SHAPE_RELEVANT_TYPES:
        return None
    if cls is FloatType:
        return "F"
    if cls is ListType:
        return _wrap("L", float_shape(expected.element_type))
    if cls is OptionType:
        return _wrap("O", float_shape(expected.value_type))
    if cls is ResultType:
        return _pair("R", float_shape(expected.ok_type), float_shape(expected.err_type))
    if cls is MapType:
        return _pair(
            "M", float_shape(expected.key_type), float_shape(expected.value_type)
        )
    if cls is TupleType:
        return _tuple(float_shape(item) for item in expected.element_types)
    return _annotation_shape(expected)


def _annotation_shape(annotation: SimpleType) -> Any:
    params = annotation.type_params
    name = annotation.name
    if name == "Float" and not params:
        return "F"
    if name == "List" and len(params) == 1:
        return _wrap("L", float_shape(params[0]))
    if name == "Option" and len(params) == 1:
        return _wrap("O", float_shape(params[0]))
    if name == "Result" and len(params) == 2:
        return _pair("R", float_shape(params[0]), float_shape(params[1]))
    if name == "Map" and len(params) == 2:
        return _pair("M", float_shape(params[0]), float_shape(params[1]))
    if name == "Tuple" and params:
        return _tuple(float_shape(item) for item in params)
    return None


def _wrap(kind: str, inner: Any) -> Any:
    return None if inner is None else (kind, inner)


def _pair(kind: str, first: Any, second: Any) -> Any:
    if first is None and second is None:
        return None
    return (kind, first, second)


def _tuple(items: Any) -> Any:
    shapes = tuple(items)
    if all(shape is None for shape in shapes):
        return None
    return ("T", shapes)


def promotion_shape(
    expected: Any,
    actual: Any,
    variants: Callable[[UserType], Variants] | None = None,
    _enclosing: tuple[tuple[UserType, UserType], ...] = (),
) -> Any:
    """Return the Float shape of ``expected`` where ``actual`` may hold an Int.

    Positions whose static type is already ``Float`` are left out, so a value
    that needs no widening is not copied.  An unknown ``actual`` falls back to
    the full ``float_shape``. *variants* looks up a user type's constructors;
    without it, user types have no shape.
    """
    if expected is actual:
        return None
    exp_cls = type(expected)
    act_cls = type(actual)
    if exp_cls is not act_cls or exp_cls is FloatType:
        return None if act_cls is FloatType else float_shape(expected)

    def shape(expected_part: Any, actual_part: Any) -> Any:
        return promotion_shape(expected_part, actual_part, variants, _enclosing)

    if exp_cls is ListType:
        return _wrap("L", shape(expected.element_type, actual.element_type))
    if exp_cls is OptionType:
        return _wrap("O", shape(expected.value_type, actual.value_type))
    if exp_cls is ResultType:
        return _pair(
            "R",
            shape(expected.ok_type, actual.ok_type),
            shape(expected.err_type, actual.err_type),
        )
    if exp_cls is MapType:
        return _pair(
            "M",
            shape(expected.key_type, actual.key_type),
            shape(expected.value_type, actual.value_type),
        )
    if exp_cls is TupleType and len(expected.element_types) == len(
        actual.element_types
    ):
        return _tuple(map(shape, expected.element_types, actual.element_types))
    if exp_cls is AsyncType:
        return _wrap("A", shape(expected.result_type, actual.result_type))
    if exp_cls is FuncType:
        # The function takes what its own type says, whatever callers pass.
        arguments = tuple(map(shape, actual.param_types, expected.param_types))
        result = shape(expected.return_type, actual.return_type)
        return function_shape(arguments, result)
    if exp_cls is UserType and variants is not None:
        return _user_shape(expected, actual, variants, _enclosing)
    return float_shape(expected)


def function_shape(arguments: tuple[Any, ...], result: Any) -> Any:
    """The shape of a function with these argument and result shapes."""
    if result is None and all(argument is None for argument in arguments):
        return None
    return ("C", arguments, result)


def _user_shape(
    expected: UserType,
    actual: UserType,
    variants: Callable[[UserType], Variants],
    enclosing: tuple[tuple[UserType, UserType], ...],
) -> Any:
    if expected.type_args == actual.type_args:
        return None
    pair = (expected, actual)
    if pair in enclosing:
        return ("@", enclosing.index(pair))
    if len(enclosing) == _MAX_NESTED_USER_TYPES:
        return None
    actual_variants = variants(actual)
    parts = {}
    for constructor, fields in variants(expected).items():
        shapes = tuple(
            (name, part)
            for (name, field), (_name, actual_field) in zip(
                fields, actual_variants.get(constructor, ())
            )
            if (
                part := promotion_shape(
                    field, actual_field, variants, (*enclosing, pair)
                )
            )
            is not None
        )
        if shapes:
            parts[constructor] = shapes
    return ("U", parts) if parts else None
