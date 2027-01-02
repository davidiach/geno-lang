"""Geno value snapshots shared by the interpreter and pure builtin helpers."""

from types import MappingProxyType
from typing import Any

from .values import ConstructorValue

_CONTAINERS = (list, dict, tuple, ConstructorValue)


def copy_value(value: Any) -> Any:
    """Deep-copy value containers while preserving explicit reference types.

    Containers are made empty and filled from a list of those still to fill,
    so a value may nest deeper than the host's recursion limit. Scalars and
    explicit reference types (Array/Vec/MutableMap/Set/Closure/etc.)
    intentionally preserve identity across bindings.
    """
    if not isinstance(value, _CONTAINERS):
        return value
    memo: dict[int, Any] = {}
    unfilled: list[tuple[Any, Any]] = []
    result = _copy_shell(value, memo, unfilled)
    while unfilled:
        source, copied = unfilled.pop()
        if isinstance(source, list):
            copied.extend(
                _copy_shell(item, memo, unfilled)
                if isinstance(item, _CONTAINERS)
                else item
                for item in source
            )
        elif isinstance(source, dict):
            for key, item in source.items():
                # A key is hashed here, so its copy is completed first.
                copied[copy_value(key)] = (
                    _copy_shell(item, memo, unfilled)
                    if isinstance(item, _CONTAINERS)
                    else item
                )
        else:
            new_fields = {
                name: _copy_shell(item, memo, unfilled)
                if isinstance(item, _CONTAINERS)
                else item
                for name, item in source.fields.items()
            }
            object.__setattr__(copied, "_fields", MappingProxyType(new_fields))
    return result


def _copy_shell(value: Any, memo: dict[int, Any], unfilled: list[Any]) -> Any:
    """The copy of *value*, listed in *unfilled* while what it holds is missing."""
    value_id = id(value)
    if value_id in memo:
        return memo[value_id]
    copied: Any
    if isinstance(value, tuple):
        # Complete at once. A tuple directly in a tuple is part of its type,
        # so this recurses no deeper than a type is written.
        return tuple(
            _copy_shell(item, memo, unfilled) if isinstance(item, _CONTAINERS) else item
            for item in value
        )
    if isinstance(value, list):
        copied = []
    elif isinstance(value, dict):
        copied = {}
    else:
        copied = ConstructorValue(value.constructor, {}, value.scope)
    memo[value_id] = copied
    unfilled.append((value, copied))
    return copied
