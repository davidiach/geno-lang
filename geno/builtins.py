"""
Geno Built-in Functions
==========================

Pure built-in function implementations for the Geno interpreter.
These functions have no dependency on interpreter state.
"""

import heapq
import math
import os
import random
import re
import time
from functools import partial
from typing import Any, Callable, Iterator

from .json_encoding import safe_repr
from .runtime_report import truncate_display
from .value_copy import copy_value
from .values import (
    ArrayValue,
    BuiltinFunction,
    Closure,
    ConstructorValue,
    MutableMapValue,
    PromotedFunction,
    RuntimeError,
    RuntimeLimitError,
    SetValue,
    TraitMethod,
    VecValue,
    int_from_text,
    int_text,
    is_int_digit_limit_error,
)

# What a function is at run time; every one displays as `<function>`.
_FUNCTION_VALUES = (Closure, BuiltinFunction, PromotedFunction, TraitMethod)

_DECIMAL_INT_RE = re.compile(r"^-?[0-9]+$")
# ASCII digits only, like _DECIMAL_INT_RE: `\d` would also match every other
# Unicode decimal digit, which `float()` accepts and JavaScript does not.
_DECIMAL_FLOAT_RE = re.compile(r"^-?(?:[0-9]+\.?[0-9]*|\.[0-9]+)$")

DEFAULT_MAX_COLLECTION_SIZE = 10_000_000
_MAX_SAFE_JS_INT = 2**53 - 1
_MIN_SAFE_JS_INT = -_MAX_SAFE_JS_INT

# Process-wide cap retained for direct builtin callers.  Builtins installed on
# an ``Interpreter`` are bound to an ``_InterpreterCap`` instead, so a live
# interpreter enforces only its own ``SandboxConfig.max_collection_size``.
_MAX_COLLECTION_SIZE: int = DEFAULT_MAX_COLLECTION_SIZE


class _InterpreterCap(int):
    """A collection cap supplied by an ``Interpreter``'s ``SandboxConfig``.

    ``_effective_max_collection_size`` treats a plain int as a *direct* caller's
    limit and narrows it with the process-wide cap, preserving the legacy
    module-level ``set_max_collection_size`` semantics.  A cap wrapped in this
    type identifies the interpreter-installed call path, which is isolated from
    that global by construction.
    """

    __slots__ = ()


def set_max_collection_size(n: int) -> None:
    """Set the module-level collection-size cap used by builtin pre-checks."""
    global _MAX_COLLECTION_SIZE
    if not isinstance(n, int) or n < 0:
        raise RuntimeError(
            f"set_max_collection_size expects non-negative int, got {n!r}"
        )
    _MAX_COLLECTION_SIZE = n


def get_max_collection_size() -> int:
    """Return the current module-level collection-size cap."""
    return _MAX_COLLECTION_SIZE


def _effective_max_collection_size(max_collection_size: int) -> int:
    """Resolve the cap a builtin should enforce for this call.

    Interpreter-installed builtins are bound to an ``_InterpreterCap`` and use
    it verbatim.  Direct module-level callers keep the legacy behavior: their
    limit is narrowed by the process-wide cap.

    Callers must pass ``max_collection_size`` through unchanged: arithmetic on
    it (``cap - 1``, ``min(cap, n)``) returns a plain ``int`` and silently
    reinstates the process-wide narrowing.  Compute with the *sizes* being
    checked instead, as the ``_check_result_string_size`` callers do.
    """
    if type(max_collection_size) is _InterpreterCap:
        return int(max_collection_size)
    return min(max_collection_size, _MAX_COLLECTION_SIZE)


def _scalar_text(value: Any) -> str:
    """``str(value)``, with an Int written in full past CPython's digit limit."""
    if type(value) is int:
        return int_text(value)
    try:
        return str(value)
    except ValueError as error:
        if not is_int_digit_limit_error(error):
            raise
    # A tuple (a Map key, say) holding such an Int.
    return safe_repr(value)


def _check_collection_size(kind: str, size: int, limit: int) -> None:
    if size > limit:
        raise RuntimeLimitError(
            f"{kind} size exceeds limit ({_scalar_text(size)} > {limit})",
            limit="collection size",
        )


def _check_result_string_size(
    func_name: str, size: int, max_collection_size: int
) -> None:
    limit = _effective_max_collection_size(max_collection_size)
    try:
        _check_collection_size("String", size, limit)
    except RuntimeLimitError as exc:
        raise RuntimeLimitError(f"{func_name}: {exc.message}", limit=exc.limit) from exc


def _require_safe_js_int(value: int, context: str) -> int:
    if value < _MIN_SAFE_JS_INT or value > _MAX_SAFE_JS_INT:
        raise RuntimeError(f"{context} exceeds JavaScript safe integer range")
    return value


def _join_strings_under_limit(
    func_name: str,
    parts: list[Any],
    separator: str,
    max_collection_size: int,
) -> str:
    string_parts = [str(part) for part in parts]
    size = sum(len(part) for part in string_parts)
    if len(string_parts) > 1:
        size += len(separator) * (len(string_parts) - 1)
    _check_result_string_size(func_name, size, max_collection_size)
    return separator.join(string_parts)


def _split_result_count(func_name: str, text: str, delimiter: str) -> int:
    if delimiter == "":
        raise RuntimeError(f"{func_name}: delimiter cannot be empty")
    return text.count(delimiter) + 1


def _replace_result_size(text: str, old: str, new: str) -> int:
    if old == "":
        return len(text) + (len(text) + 1) * len(new)
    return len(text) + text.count(old) * (len(new) - len(old))


def _require_list(name: str, value: Any) -> None:
    if not isinstance(value, list):
        raise RuntimeError(f"{name} expects list, got {type(value).__name__}")


def _require_str(name: str, value: Any, label: str | None = None) -> None:
    if not isinstance(value, str):
        if label:
            raise RuntimeError(
                f"{name} {label} must be a string, got {type(value).__name__}"
            )
        raise RuntimeError(f"{name} expects string, got {type(value).__name__}")


def _require_int(name: str, value: Any, label: str) -> None:
    if not isinstance(value, int):
        raise RuntimeError(f"{name} {label} must be an integer")


def _require_pair(name: str, value: Any) -> tuple[Any, Any]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise RuntimeError(f"{name}: each element must be a (key, value) pair")
    return value[0], value[1]


def _trunc_int_div(a: int, b: int) -> int:
    """Integer division with truncation-toward-zero semantics."""
    quotient = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        quotient = -quotient
    return quotient


def builtin_length(lst: list[Any] | str | bytes | ArrayValue) -> int:
    if not isinstance(lst, (list, str, bytes, ArrayValue)):
        raise RuntimeError(
            f"length expects list, string, bytes, or array, got {type(lst).__name__}"
        )
    return len(lst)


def builtin_head(lst: list[Any]) -> Any:
    _require_list("head", lst)
    if not lst:
        raise RuntimeError("head of empty list")
    return lst[0]


def builtin_tail(lst: list[Any]) -> list[Any]:
    _require_list("tail", lst)
    if not lst:
        raise RuntimeError("tail of empty list")
    return lst[1:]


def builtin_append(
    lst: list[Any], item: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[Any]:
    _require_list("append", lst)
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("List", len(lst) + 1, limit)
    return lst + [item]


def builtin_concat(
    lst1: list[Any],
    lst2: list[Any],
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> list[Any]:
    if not isinstance(lst1, list) or not isinstance(lst2, list):
        raise RuntimeError("concat expects two lists")
    # Pre-check to avoid allocating a huge list before the interpreter's
    # post-call size check can fire.
    expected = len(lst1) + len(lst2)
    limit = _effective_max_collection_size(max_collection_size)
    if expected > limit:
        raise RuntimeLimitError(
            f"List size exceeds limit ({_scalar_text(expected)} > {limit})",
            limit="collection size",
        )
    return lst1 + lst2


def holds_nan(value: Any) -> bool:
    """Whether *value* is or contains a nan, so that it equals nothing.

    Python's ``==`` and ``in`` take two references to one object in a
    collection as equal without comparing them. That is only wrong for nan, so
    a positive answer from them stands unless the value holds one.
    """
    pending: list[Any] = [(value,)]
    seen: set[int] = set()
    while pending:
        for item in pending.pop():
            kind = type(item)
            if kind is float:
                if item != item:
                    return True
                continue
            if kind in (int, str, bool, bytes) or item is None or id(item) in seen:
                continue
            seen.add(id(item))
            if isinstance(item, (list, tuple)):
                pending.append(item)
            elif isinstance(item, ConstructorValue):
                pending.append(item.fields.values())
            elif isinstance(item, (ArrayValue, VecValue)):
                pending.append(item._elements)
            elif isinstance(item, SetValue):
                pending.append(item._data)
            elif isinstance(item, (dict, MutableMapValue)):
                entries = item if isinstance(item, dict) else item._data
                pending += [entries.keys(), entries.values()]
    return False


def builtin_contains(lst: list[Any], item: Any) -> bool:
    _require_list("contains", lst)
    return item in lst and not holds_nan(item)


def builtin_split(
    s: str, sep: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[str]:
    if not isinstance(s, str) or not isinstance(sep, str):
        raise RuntimeError("split expects strings")
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("List", _split_result_count("split", s, sep), limit)
    return s.split(sep)


def builtin_join(
    lst: list[Any], sep: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> str:
    if not isinstance(lst, list) or not isinstance(sep, str):
        raise RuntimeError("join expects list and string")
    return _join_strings_under_limit("join", lst, sep, max_collection_size)


def builtin_trim(s: str) -> str:
    _require_str("trim", s)
    return s.strip()


def builtin_to_lower(s: str) -> str:
    _require_str("to_lower", s)
    return s.lower()


def builtin_to_upper(s: str) -> str:
    _require_str("to_upper", s)
    return s.upper()


def builtin_replace(
    text: str,
    old: str,
    new: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    _require_str("replace", text)
    _require_str("replace", old, "old")
    _require_str("replace", new, "new")
    _check_result_string_size(
        "replace", _replace_result_size(text, old, new), max_collection_size
    )
    return text.replace(old, new)


def builtin_ends_with(text: str, suffix: str) -> bool:
    _require_str("ends_with", text)
    _require_str("ends_with", suffix, "suffix")
    return text.endswith(suffix)


def builtin_split_once(s: str, sep: str) -> ConstructorValue:
    if not isinstance(s, str) or not isinstance(sep, str):
        raise RuntimeError("split_once expects strings")
    if sep == "":
        raise RuntimeError("split_once: delimiter cannot be empty")
    if sep in s:
        parts = s.split(sep, 1)
        return ConstructorValue("Some", {"value": (parts[0], parts[1])})
    return ConstructorValue("None", {})


def builtin_divide(a: int | float, b: int | float) -> int | float:
    if b == 0:
        raise RuntimeError("Division by zero")
    if isinstance(a, int) and isinstance(b, int):
        return _trunc_int_div(a, b)
    return a / b


def builtin_sqrt(x: int | float) -> float:
    if x < 0:
        raise RuntimeError("sqrt of negative number")
    return math.sqrt(x)


def builtin_floor(x: int | float) -> int:
    return _require_safe_js_int(math.floor(x), "floor result")


def builtin_ceil(x: int | float) -> int:
    return _require_safe_js_int(math.ceil(x), "ceil result")


def builtin_round(x: int | float) -> int:
    base = math.floor(x)
    rounded = base + (1 if x - base >= 0.5 else 0)
    return _require_safe_js_int(rounded, "round result")


def builtin_float_to_int(x: int | float) -> int:
    return _require_safe_js_int(int(x), "float_to_int result")


def builtin_parse_int(s: str) -> ConstructorValue:
    if not isinstance(s, str):
        raise RuntimeError(f"parse_int expects string, got {type(s).__name__}")
    if len(s) > 1000:
        raise RuntimeError("parse_int: input string too long (max 1000 characters)")
    trimmed = s.strip()
    if _DECIMAL_INT_RE.fullmatch(trimmed) is None:
        return ConstructorValue("None", {})
    try:
        value = int(trimmed)
    except ValueError:
        return ConstructorValue("None", {})
    if value < _MIN_SAFE_JS_INT or value > _MAX_SAFE_JS_INT:
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": value})


def builtin_parse_float(s: str) -> ConstructorValue:
    if not isinstance(s, str):
        raise RuntimeError(f"parse_float expects string, got {type(s).__name__}")
    if len(s) > 1000:
        raise RuntimeError("parse_float: input string too long (max 1000 characters)")
    # Validate and convert the same trimmed text. `float()` strips less than
    # `str.strip()` does (not U+001C-U+001F), so given `s` it would reject
    # input that passes the check.
    trimmed = s.strip()
    if _DECIMAL_FLOAT_RE.fullmatch(trimmed) is None:
        return ConstructorValue("None", {})
    try:
        value = float(trimmed)
    except ValueError:
        return ConstructorValue("None", {})
    if not math.isfinite(value):
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": value})


def builtin_reverse(lst: list[Any]) -> list[Any]:
    _require_list("reverse", lst)
    return lst[::-1]


def builtin_bit_or(a: int, b: int) -> int:
    _require_int("bit_or", a, "a")
    _require_int("bit_or", b, "b")
    return a | b


def builtin_range(
    *args: int, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[int]:
    if len(args) == 1:
        start, end, step = 0, args[0], 1
    elif len(args) == 2:
        start, end = args
        step = 1
    elif len(args) == 3:
        start, end, step = args
    else:
        raise RuntimeError(f"range expects 1 to 3 arguments, got {len(args)}")
    _require_int("range", start, "start")
    _require_int("range", end, "end")
    _require_int("range", step, "step")
    if step == 0:
        raise RuntimeError("range step cannot be zero")
    if step > 0 and start >= end:
        return []
    if step < 0 and start <= end:
        return []
    size = abs((end - start + step - (1 if step > 0 else -1)) // step)
    limit = _effective_max_collection_size(max_collection_size)
    if size > limit:
        raise RuntimeLimitError(
            f"List size exceeds limit ({_scalar_text(size)} > {limit})",
            limit="collection size",
        )
    return list(range(start, end, step))


def builtin_substring(s: str, start: int, stop: int) -> str:
    _require_str("substring", s)
    _require_int("substring", start, "start")
    _require_int("substring", stop, "stop")
    start = max(0, start)
    stop = min(len(s), stop)
    return s[start:stop]


def builtin_format(
    template: str,
    values: list[Any],
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    _require_str("format", template)
    _require_list("format", values)
    parts = template.split("{}")
    if len(parts) - 1 != len(values):
        raise RuntimeError(
            f"format: expected {len(parts) - 1} values, got {len(values)}"
        )
    value_parts = [_scalar_text(value) for value in values]
    size = sum(len(part) for part in parts) + sum(len(part) for part in value_parts)
    _check_result_string_size("format", size, max_collection_size)
    result = parts[0]
    for i, val in enumerate(value_parts):
        result += val + parts[i + 1]
    return result


def builtin_char_code(s: str) -> int:
    _require_str("char_code", s)
    if len(s) == 0:
        raise RuntimeError("char_code: empty string")
    return ord(s[0])


def builtin_from_char_code(n: int) -> str:
    _require_int("from_char_code", n, "code")
    if n < 0 or n > 0x10FFFF:
        raise RuntimeError(f"from_char_code: code point {_scalar_text(n)} out of range")
    return chr(n)


def builtin_set_at(lst: list[Any], index: int, value: Any) -> list[Any]:
    _require_list("set_at", lst)
    _require_int("set_at", index, "index")
    if index < 0 or index >= len(lst):
        raise RuntimeError("set_at index out of range")
    updated = list(lst)
    updated[index] = value
    return updated


def builtin_slice(lst: list[Any], start: int, end: int) -> list[Any]:
    _require_list("slice", lst)
    _require_int("slice", start, "start")
    _require_int("slice", end, "end")
    start = max(0, start)
    end = min(len(lst), end)
    return lst[start:end]


def _widen_mixed(result: Any, *operands: Any) -> Any:
    """An Int result from mixed Int/Float operands is a Float (#137)."""
    if type(result) is int and any(isinstance(each, float) for each in operands):
        return float(result)
    return result


def builtin_max(a: Any, b: Any) -> Any:
    return _widen_mixed(a if a >= b else b, a, b)


def builtin_min(a: Any, b: Any) -> Any:
    return _widen_mixed(a if a <= b else b, a, b)


def builtin_sum(lst: list[Any]) -> int:
    _require_list("sum", lst)
    total: int = sum(lst, 0)
    return total


def builtin_float_sum(lst: list[Any]) -> float:
    _require_list("float_sum", lst)
    # Not sum(): from Python 3.12 it compensates float rounding, so the result
    # would depend on the host and differ from fold and JavaScript.
    total = 0.0
    for item in lst:
        total += item
    return total


def _extreme_option(name: str, lst: list[Any], pick: Any) -> ConstructorValue:
    _require_list(name, lst)
    if not lst:
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": pick(lst, key=_geno_sort_key)})


def builtin_list_min(lst: list[Any]) -> ConstructorValue:
    """The least element in the natural order, or None for an empty list."""
    return _extreme_option("list_min", lst, min)


def builtin_list_max(lst: list[Any]) -> ConstructorValue:
    """The greatest element in the natural order, or None for an empty list."""
    return _extreme_option("list_max", lst, max)


def builtin_is_empty(lst: list[Any]) -> bool:
    _require_list("is_empty", lst)
    return not lst


def builtin_list_index_of(lst: list[Any], item: Any) -> ConstructorValue:
    """The index of the first element equal to ``item``, or None."""
    _require_list("list_index_of", lst)
    for index, element in enumerate(lst):
        if element == item:
            if holds_nan(item):
                break
            return ConstructorValue("Some", {"value": index})
    return ConstructorValue("None", {})


def builtin_unique(lst: list[Any]) -> list[Any]:
    """The first occurrence of each element, in order."""
    _require_list("unique", lst)
    result: list[Any] = []
    seen: set[Any] = set()
    for item in lst:
        try:
            if item in seen and not holds_nan(item):
                continue
            seen.add(item)
        except TypeError:  # an unhashable value (a list): compare instead
            if item in result and not holds_nan(item):
                continue
        result.append(item)
    return result


def builtin_starts_with(s: str, prefix: str) -> bool:
    if not isinstance(s, str) or not isinstance(prefix, str):
        raise RuntimeError("starts_with expects strings")
    return s.startswith(prefix)


def builtin_to_chars(s: str) -> list[str]:
    _require_str("to_chars", s)
    return list(s)


def builtin_is_some(opt: Any) -> bool:
    if isinstance(opt, ConstructorValue):
        return bool(opt.constructor == "Some")
    return False


def builtin_is_none(opt: Any) -> bool:
    if isinstance(opt, ConstructorValue):
        return bool(opt.constructor == "None")
    return opt is None


def builtin_panic(message: Any) -> Any:
    """End the program with *message*; Geno code cannot recover from a panic."""
    from .diagnostics import ErrorCode

    if not isinstance(message, str):
        raise RuntimeError(f"panic expects String, got {type(message).__name__}")
    raise RuntimeError(message, error_code=ErrorCode.RUNTIME_PANIC)


def builtin_unwrap(opt: Any) -> Any:
    if isinstance(opt, ConstructorValue):
        if opt.constructor == "Some":
            if "value" not in opt.fields:
                raise RuntimeError("unwrap: malformed Some missing 'value' field")
            return opt.fields["value"]
        elif opt.constructor == "None":
            raise RuntimeError("unwrap called on None")
    if opt is None:
        raise RuntimeError("unwrap called on None")
    raise RuntimeError(f"unwrap expects Option, got {type(opt).__name__}")


def builtin_unwrap_or(opt: Any, default: Any) -> Any:
    if isinstance(opt, ConstructorValue):
        if opt.constructor == "Some":
            return opt.fields.get("value")
        elif opt.constructor == "None":
            return default
    if opt is None:
        return default
    raise RuntimeError(f"unwrap_or expects Option, got {type(opt).__name__}")


def builtin_map_insert(
    m: dict[Any, Any],
    key: Any,
    value: Any,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> dict[Any, Any]:
    if not isinstance(m, dict):
        raise RuntimeError(f"map_insert expects map, got {type(m).__name__}")
    limit = _effective_max_collection_size(max_collection_size)
    if key not in m:
        _check_collection_size("Map", len(m) + 1, limit)
    new_map = dict(m)
    new_map[key] = value
    return new_map


def builtin_map_get(m: dict[Any, Any], key: Any) -> ConstructorValue:
    if not isinstance(m, dict):
        raise RuntimeError(f"map_get expects map, got {type(m).__name__}")
    if key in m:
        return ConstructorValue("Some", {"value": m[key]})
    return ConstructorValue("None", {})


def builtin_clock_now() -> int:
    return int(time.time())


# Directives supported by the narrow clock/datetime format/parse contract.
# See geno/std/DateTime.geno for the documented subset.
_CLOCK_DIRECTIVES: frozenset[str] = frozenset({"Y", "m", "d", "H", "M", "S", "%"})


def _validate_clock_fmt(func_name: str, fmt: str) -> None:
    """Reject any ``%X`` directive outside the documented subset.

    Guarantees that the interpreter honors the same narrow contract as the
    compiled Python and JS runtimes, so ``clock_format("%j", ...)`` no longer
    silently differs across backends.
    """
    i = 0
    n = len(fmt)
    while i < n:
        if fmt[i] == "%":
            if i + 1 >= n:
                raise RuntimeError(
                    f"{func_name}: trailing '%' with no directive in format string"
                )
            nxt = fmt[i + 1]
            if nxt not in _CLOCK_DIRECTIVES:
                raise RuntimeError(
                    f"{func_name}: unsupported format directive '%{nxt}' "
                    "(supported: %Y %m %d %H %M %S %%)"
                )
            i += 2
        else:
            i += 1


def _reject_repeated_clock_directive(fmt: str) -> None:
    """Each directive names one field of the parsed time, so it may occur once."""
    seen: set[str] = set()
    for directive in re.findall("%(.)", fmt, re.DOTALL):
        if directive != "%" and directive in seen:
            raise RuntimeError(
                f"clock_parse: directive '%{directive}' appears more than once "
                "in format string"
            )
        seen.add(directive)


# The first second of the year 10000.
_CLOCK_FORMAT_END = 253_402_300_800

# ASCII digits only: `\d` would match every Unicode decimal digit here, unlike
# in JavaScript.
_CLOCK_PARSE_DIRECTIVES: dict[str, str] = {
    "%Y": r"(?P<Y>[0-9]{4})",
    "%m": r"(?P<m>[0-9]{2})",
    "%d": r"(?P<d>[0-9]{2})",
    "%H": r"(?P<H>[0-9]{2})",
    "%M": r"(?P<M>[0-9]{2})",
    "%S": r"(?P<S>[0-9]{2})",
}


def _clock_parse_pattern(fmt: str) -> str:
    parts: list[str] = []
    i = 0
    while i < len(fmt):
        if i + 1 < len(fmt) and fmt[i : i + 2] == "%%":
            parts.append("%")
            i += 2
        elif i + 1 < len(fmt) and fmt[i : i + 2] in _CLOCK_PARSE_DIRECTIVES:
            parts.append(_CLOCK_PARSE_DIRECTIVES[fmt[i : i + 2]])
            i += 2
        else:
            parts.append(re.escape(fmt[i]))
            i += 1
    return "".join(parts)


def builtin_clock_format(timestamp: int | float, fmt: str) -> str:
    """Format Unix timestamp to string."""
    from datetime import datetime, timezone

    if not isinstance(timestamp, (int, float)):
        raise RuntimeError("clock_format: timestamp must be a number")
    if not isinstance(fmt, str):
        raise RuntimeError("clock_format: fmt must be a string")
    if timestamp < 0:
        raise RuntimeError(
            "clock_format: negative timestamps (pre-1970) are not supported"
        )
    if not timestamp < _CLOCK_FORMAT_END:  # nan too
        raise RuntimeError(
            "clock_format: timestamp must be finite and before the year 10000"
        )
    _validate_clock_fmt("clock_format", fmt)
    # Whole seconds: fromtimestamp() would round a fraction up to the next one.
    dt = datetime.fromtimestamp(math.floor(timestamp), tz=timezone.utc)
    # Not strftime(): the host's C library decides what it does with NUL and
    # surrogate characters in the format.
    fields = {
        "Y": f"{dt.year:04}",
        "m": f"{dt.month:02}",
        "d": f"{dt.day:02}",
        "H": f"{dt.hour:02}",
        "M": f"{dt.minute:02}",
        "S": f"{dt.second:02}",
        "%": "%",
    }
    return re.sub("%(.)", lambda match: fields[match[1]], fmt)


def builtin_clock_parse(text: str, fmt: str) -> ConstructorValue:
    """Parse date string to Unix timestamp or None."""
    from datetime import datetime, timezone

    if not isinstance(text, str):
        raise RuntimeError("clock_parse: text must be a string")
    if not isinstance(fmt, str):
        raise RuntimeError("clock_parse: fmt must be a string")
    _validate_clock_fmt("clock_parse", fmt)
    _reject_repeated_clock_directive(fmt)
    match = re.fullmatch(_clock_parse_pattern(fmt), text)
    if match is None:
        return ConstructorValue("None", {})
    groups = match.groupdict()
    try:
        dt = datetime(
            int(groups.get("Y", "1970")),
            int(groups.get("m", "1")),
            int(groups.get("d", "1")),
            int(groups.get("H", "0")),
            int(groups.get("M", "0")),
            int(groups.get("S", "0")),
            tzinfo=timezone.utc,
        )
        return ConstructorValue("Some", {"value": dt.timestamp()})
    except ValueError:
        return ConstructorValue("None", {})


def builtin_clock_elapsed(start: int | float, end_time: int | float) -> float:
    """Difference in seconds between two timestamps."""
    if not isinstance(start, (int, float)):
        raise RuntimeError("clock_elapsed: start must be a number")
    if not isinstance(end_time, (int, float)):
        raise RuntimeError("clock_elapsed: end_time must be a number")
    return float(end_time) - float(start)


def builtin_random_int(min_val: int, max_val: int) -> int:
    if not isinstance(min_val, int) or not isinstance(max_val, int):
        raise RuntimeError("random_int expects integer arguments")
    if min_val > max_val:
        raise RuntimeError("random_int: lower bound must be <= upper bound")
    return random.randint(min_val, max_val)


def builtin_random_float() -> float:
    return random.random()


def builtin_array_new(
    size: int, default: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ArrayValue:
    if not isinstance(size, int):
        raise RuntimeError("array_new size must be an integer")
    if size < 0:
        raise RuntimeError(
            f"array_new size must be non-negative, got {_scalar_text(size)}"
        )
    limit = _effective_max_collection_size(max_collection_size)
    if size > limit:
        raise RuntimeLimitError(
            f"Array size exceeds limit ({_scalar_text(size)} > {limit})",
            limit="collection size",
        )
    return ArrayValue([copy_value(default) for _ in range(size)])


def builtin_array_from_list(
    lst: list[Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ArrayValue:
    _require_list("array_from_list", lst)
    limit = _effective_max_collection_size(max_collection_size)
    if len(lst) > limit:
        raise RuntimeLimitError(
            f"Array size exceeds limit ({len(lst)} > {limit})", limit="collection size"
        )
    return ArrayValue([copy_value(item) for item in lst])


def builtin_array_get(arr: ArrayValue, index: int) -> Any:
    if not isinstance(arr, ArrayValue):
        raise RuntimeError(f"array_get expects array, got {type(arr).__name__}")
    if not isinstance(index, int):
        raise RuntimeError("array_get index must be an integer")
    if index < 0 or index >= len(arr):
        raise RuntimeError(
            f"array_get index {_scalar_text(index)} out of bounds (length {len(arr)})"
        )
    return arr[index]


def builtin_array_set(arr: ArrayValue, index: int, value: Any) -> None:
    if not isinstance(arr, ArrayValue):
        raise RuntimeError(f"array_set expects array, got {type(arr).__name__}")
    if not isinstance(index, int):
        raise RuntimeError("array_set index must be an integer")
    if index < 0 or index >= len(arr):
        raise RuntimeError(
            f"array_set index {_scalar_text(index)} out of bounds (length {len(arr)})"
        )
    arr[index] = copy_value(value)
    return None


def builtin_array_length(arr: ArrayValue) -> int:
    if not isinstance(arr, ArrayValue):
        raise RuntimeError(f"array_length expects array, got {type(arr).__name__}")
    return len(arr)


def builtin_array_to_list(arr: ArrayValue) -> list[Any]:
    if not isinstance(arr, ArrayValue):
        raise RuntimeError(f"array_to_list expects array, got {type(arr).__name__}")
    return list(arr._elements)


def _geno_sort_key(value: Any, _seen: set[int] | None = None) -> tuple[Any, ...]:
    if _seen is None:
        _seen = set()

    if isinstance(
        value, (list, dict, tuple, ArrayValue, MutableMapValue, SetValue, VecValue)
    ):
        obj_id = id(value)
        if obj_id in _seen:
            return (98, "cycle")
        _seen = _seen | {obj_id}

    if value is None:
        return (0,)
    if isinstance(value, bool):
        return (1, value)
    if isinstance(value, (int, float)):
        # nan sorts after every other number: nothing compares less or greater.
        return (2, value) if value == value else (3,)
    if isinstance(value, str):
        return (4, value)
    if isinstance(value, bytes):
        return (13, tuple(value))
    if isinstance(value, tuple):
        return (5, tuple(_geno_sort_key(item, _seen) for item in value))
    if isinstance(value, ConstructorValue):
        fields = tuple(
            (field_name, _geno_sort_key(field_value, _seen))
            for field_name, field_value in value.fields.items()
        )
        return (6, value.constructor, fields)
    if isinstance(value, list):
        return (7, tuple(_geno_sort_key(item, _seen) for item in value))
    if isinstance(value, ArrayValue):
        return (8, tuple(_geno_sort_key(item, _seen) for item in value._elements))
    if isinstance(value, MutableMapValue):
        entries = sorted(
            (
                (_geno_sort_key(key, _seen), _geno_sort_key(item, _seen))
                for key, item in value._data.items()
            ),
            key=lambda entry: entry[0],
        )
        return (9, tuple(entries))
    if isinstance(value, dict):
        entries = sorted(
            (
                (_geno_sort_key(key, _seen), _geno_sort_key(item, _seen))
                for key, item in value.items()
            ),
            key=lambda entry: entry[0],
        )
        return (10, tuple(entries))
    if isinstance(value, SetValue):
        return (
            11,
            tuple(sorted(_geno_sort_key(item, _seen) for item in value._data)),
        )
    if isinstance(value, VecValue):
        return (12, tuple(_geno_sort_key(item, _seen) for item in value._elements))
    return (99, type(value).__name__, repr(value))


def _format_string_literal(value: str) -> str:
    """Return Geno's canonical double-quoted string representation."""
    backslash = chr(92)
    escapes = {
        backslash: backslash + backslash,
        '"': backslash + '"',
        chr(8): backslash + "b",
        chr(12): backslash + "f",
        chr(10): backslash + "n",
        chr(13): backslash + "r",
        chr(9): backslash + "t",
    }
    parts = ['"']
    for char in value:
        escaped = escapes.get(char)
        if escaped is not None:
            parts.append(escaped)
        elif ord(char) < 0x20 or "\ud800" <= char <= "\udfff":
            parts.append(backslash + "u" + f"{ord(char):04x}")
        else:
            parts.append(char)
    parts.append('"')
    return "".join(parts)


def format_value(value: Any, _seen: set[int] | None = None) -> str:
    """Format a value for display.

    Uses a *_seen* set (of ``id``s) to detect cycles in nested structures.
    """
    if _seen is None:
        _seen = set()

    obj_id = id(value)
    if isinstance(
        value, (list, dict, tuple, ArrayValue, MutableMapValue, SetValue, VecValue)
    ):
        if obj_id in _seen:
            if isinstance(value, ArrayValue):
                return "Array([...])"
            if isinstance(value, MutableMapValue):
                return "MutableMap({...})"
            if isinstance(value, SetValue):
                return "Set({...})"
            if isinstance(value, VecValue):
                return "Vec([...])"
            return "[...]" if isinstance(value, list) else "{...}"
        _seen = _seen | {obj_id}

    if isinstance(value, SetValue):
        elements = ", ".join(
            format_value(e, _seen) for e in sorted(value._data, key=_geno_sort_key)
        )
        return f"Set({{{elements}}})"
    if isinstance(value, ArrayValue):
        elements = ", ".join(format_value(e, _seen) for e in value._elements)
        return f"Array([{elements}])"
    if isinstance(value, MutableMapValue):
        items = ", ".join(
            f"{format_value(k, _seen)}: {format_value(v, _seen)}"
            for k, v in value._data.items()
        )
        return f"MutableMap({{{items}}})"
    if isinstance(value, VecValue):
        elements = ", ".join(format_value(e, _seen) for e in value._elements)
        return f"Vec([{elements}])"
    if isinstance(value, list):
        elements = ", ".join(format_value(e, _seen) for e in value)
        return f"[{elements}]"
    if isinstance(value, tuple):
        elements = ", ".join(format_value(e, _seen) for e in value)
        suffix = "," if len(value) == 1 else ""
        return f"({elements}{suffix})"
    if isinstance(value, dict):
        items = ", ".join(
            f"{format_value(k, _seen)}: {format_value(v, _seen)}"
            for k, v in value.items()
        )
        return f"{{{items}}}"
    if isinstance(value, ConstructorValue):
        if not value.fields:
            return str(value.constructor)
        field_strs = ", ".join(
            f"{key}: {format_value(field_value, _seen)}"
            for key, field_value in value.fields.items()
        )
        return f"{value.constructor}({field_strs})"
    if isinstance(value, _FUNCTION_VALUES) or callable(value):
        return "<function>"
    if isinstance(value, str):
        return _format_string_literal(value)
    if isinstance(value, bytes):
        return f"Bytes({value.hex()})"
    if value is None:
        return "()"
    if isinstance(value, bool):
        return "true" if value else "false"
    return _scalar_text(value)


class _DisplayLimitReached(Exception):
    """The bounded renderer has more than its limit: stop walking the value."""


class _BoundedDisplayWriter:
    __slots__ = ("display_limit", "parts", "size")

    def __init__(self, limit: int) -> None:
        self.display_limit = limit
        self.size = 0
        self.parts: list[str] = []

    def append(self, text: str) -> None:
        self.parts.append(text)
        self.size += len(text)
        if self.size > self.display_limit:
            raise _DisplayLimitReached


def format_value_bounded(value: Any, limit: int) -> str:
    """``format_value(value)``, truncated to *limit* code points, at bounded cost.

    The result is exactly what truncating the full rendering would give (its
    first ``limit - 3`` code points and ``...`` when it is longer than
    *limit*), but the walk stops as soon as more than *limit* code points
    are written, so the cost depends on the limit and not on the value's
    size. Contract failures render argument and result values with it
    (proposal 0018); property checks raise and discard many of them.
    """
    writer = _BoundedDisplayWriter(limit)
    try:
        _write_display_value(value, writer, frozenset())
    except _DisplayLimitReached:
        pass
    return truncate_display("".join(writer.parts), limit)


class _GuardedDisplayWriter(_BoundedDisplayWriter):
    """A bounded writer that also calls *check*, which may raise, as it goes."""

    __slots__ = ("check",)

    def __init__(self, limit: int, check: Callable[[], None]) -> None:
        super().__init__(limit)
        self.check = check

    def append(self, text: str) -> None:
        # Spelled out: a call of the base method slows printing by a tenth.
        parts = self.parts
        parts.append(text)
        self.size += len(text)
        if self.size > self.display_limit:
            raise _DisplayLimitReached
        if len(parts) % 1024 == 0:
            self.check()


def format_value_within(
    value: Any, limit: int, check: Callable[[], None]
) -> str | None:
    """``format_value(value)``, or None when it is longer than *limit* code points.

    Stops at the limit, as format_value_bounded does: a value that holds the
    same part many times can have a text far larger than itself. *check* runs
    regularly and raises when the run is out of time.
    """
    writer = _GuardedDisplayWriter(limit, check)
    try:
        _write_display_value(value, writer, frozenset())
    except _DisplayLimitReached:
        return None
    return "".join(writer.parts)


def _write_display_value(
    value: Any, writer: _BoundedDisplayWriter, seen: frozenset[int]
) -> None:
    """Write ``format_value(value)`` piece by piece (see format_value_bounded)."""
    append = writer.append
    if isinstance(value, (int, float)):
        boolean = "true" if value else "false"
        append(boolean if isinstance(value, bool) else _scalar_text(value))
        return
    if isinstance(
        value, (list, dict, tuple, ArrayValue, MutableMapValue, SetValue, VecValue)
    ):
        if id(value) in seen:
            if isinstance(value, ArrayValue):
                append("Array([...])")
            elif isinstance(value, MutableMapValue):
                append("MutableMap({...})")
            elif isinstance(value, SetValue):
                append("Set({...})")
            elif isinstance(value, VecValue):
                append("Vec([...])")
            else:
                append("[...]" if isinstance(value, list) else "{...}")
            return
        seen = seen | {id(value)}

    if isinstance(value, SetValue):
        data = value._data
        # Enough elements for any limit: each renders to at least one code
        # point. heapq.nsmallest is documented equal to sorted(...)[:n].
        wanted = writer.display_limit + 1
        ordered = (
            sorted(data, key=_geno_sort_key)
            if len(data) <= wanted
            else heapq.nsmallest(wanted, data, key=_geno_sort_key)
        )
        _write_display_items("Set({", ordered, "})", writer, seen)
    elif isinstance(value, ArrayValue):
        _write_display_items("Array([", value._elements, "])", writer, seen)
    elif isinstance(value, MutableMapValue):
        _write_display_entries("MutableMap({", value._data, "})", writer, seen)
    elif isinstance(value, VecValue):
        _write_display_items("Vec([", value._elements, "])", writer, seen)
    elif isinstance(value, list):
        _write_display_items("[", value, "]", writer, seen)
    elif isinstance(value, tuple):
        _write_display_items("(", value, ",)" if len(value) == 1 else ")", writer, seen)
    elif isinstance(value, dict):
        _write_display_entries("{", value, "}", writer, seen)
    elif isinstance(value, ConstructorValue):
        if not value.fields:
            append(str(value.constructor))
            return
        append(f"{value.constructor}(")
        for index, (key, field_value) in enumerate(value.fields.items()):
            append(f"{', ' if index else ''}{key}: ")
            _write_display_value(field_value, writer, seen)
        append(")")
    elif isinstance(value, _FUNCTION_VALUES) or callable(value):
        append("<function>")
    elif isinstance(value, str):
        # Escaping is per character, so the escaped head of the string is the
        # head of its full rendering; never escape more than can be shown.
        head = value[: writer.display_limit + 1]
        quoted = _format_string_literal(head)
        append(quoted if len(head) == len(value) else quoted[:-1])
        if len(head) != len(value):
            raise _DisplayLimitReached
    elif isinstance(value, bytes):
        append("Bytes(")
        head_bytes = value[: (writer.display_limit // 2) + 2]
        append(head_bytes.hex())
        if len(head_bytes) == len(value):
            append(")")
        else:
            raise _DisplayLimitReached
    else:
        append(format_value(value))


def _write_display_items(
    opening: str,
    items: Any,
    closing: str,
    writer: _BoundedDisplayWriter,
    seen: frozenset[int],
) -> None:
    writer.append(opening)
    for index, item in enumerate(items):
        if index:
            writer.append(", ")
        _write_display_value(item, writer, seen)
    writer.append(closing)


def _write_display_entries(
    opening: str,
    entries: Any,
    closing: str,
    writer: _BoundedDisplayWriter,
    seen: frozenset[int],
) -> None:
    writer.append(opening)
    for index, (key, item) in enumerate(entries.items()):
        if index:
            writer.append(", ")
        _write_display_value(key, writer, seen)
        writer.append(": ")
        _write_display_value(item, writer, seen)
    writer.append(closing)


def stringify_value(value: Any, _seen: set[int] | None = None) -> str:
    """Format a value for direct callers using the legacy process-wide cap."""
    writer = _StringifyWriter("to_string", _MAX_COLLECTION_SIZE)
    _write_stringify_value(value, writer, _seen or set(), top_level=True)
    return writer.result()


def _bounded_stringify_value(
    value: Any,
    _seen: set[int] | None = None,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Format an installed to_string value with an explicit collection cap."""
    writer = _StringifyWriter("to_string", max_collection_size)
    _write_stringify_value(value, writer, _seen or set(), top_level=True)
    return writer.result()


class _StringifyWriter:
    def __init__(self, func_name: str, limit: int):
        self.func_name = func_name
        self.limit = limit
        self.size = 0
        self.parts: list[str] = []

    def append(self, text: str) -> None:
        next_size = self.size + len(text)
        if next_size > self.limit:
            raise RuntimeLimitError(
                f"{self.func_name}: String size exceeds limit "
                f"({next_size} > {self.limit})",
                limit="collection size",
            )
        self.size = next_size
        self.parts.append(text)

    def result(self) -> str:
        return "".join(self.parts)


def _write_stringify_value(
    value: Any,
    writer: _StringifyWriter,
    _seen: set[int],
    *,
    top_level: bool = False,
) -> None:
    seen = _seen

    obj_id = id(value)
    if isinstance(value, (list, dict, tuple, ArrayValue, SetValue, VecValue)):
        if obj_id in seen:
            if isinstance(value, ArrayValue):
                writer.append("Array([...])")
                return
            if isinstance(value, SetValue):
                writer.append("Set({...})")
                return
            if isinstance(value, VecValue):
                writer.append("Vec([...])")
                return
            if isinstance(value, dict):
                writer.append("{...}")
                return
            writer.append("[...]" if isinstance(value, list) else "(...)")
            return
        seen = seen | {obj_id}

    if isinstance(value, str):
        writer.append(value if top_level else _format_string_literal(value))
        return
    if isinstance(value, bytes):
        needed = writer.size + 7 + len(value) * 2
        if needed > writer.limit:
            raise RuntimeLimitError(
                f"{writer.func_name}: String size exceeds limit "
                f"({needed} > {writer.limit})",
                limit="collection size",
            )
        writer.append(f"Bytes({value.hex()})")
        return
    if value is None:
        writer.append("()")
        return
    if isinstance(value, bool):
        writer.append("true" if value else "false")
        return
    if isinstance(value, SetValue):
        writer.append("Set({")
        for index, element in enumerate(sorted(value._data, key=_geno_sort_key)):
            if index:
                writer.append(", ")
            _write_stringify_value(element, writer, seen)
        writer.append("})")
        return
    if isinstance(value, ArrayValue):
        writer.append("Array([")
        for index, element in enumerate(value._elements):
            if index:
                writer.append(", ")
            _write_stringify_value(element, writer, seen)
        writer.append("])")
        return
    if isinstance(value, VecValue):
        writer.append("Vec([")
        for index, element in enumerate(value._elements):
            if index:
                writer.append(", ")
            _write_stringify_value(element, writer, seen)
        writer.append("])")
        return
    if isinstance(value, list):
        writer.append("[")
        for index, element in enumerate(value):
            if index:
                writer.append(", ")
            _write_stringify_value(element, writer, seen)
        writer.append("]")
        return
    if isinstance(value, tuple):
        if not value:
            writer.append("()")
            return
        writer.append("(")
        for index, element in enumerate(value):
            if index:
                writer.append(", ")
            _write_stringify_value(element, writer, seen)
        if len(value) == 1:
            writer.append(",")
        writer.append(")")
        return
    if isinstance(value, MutableMapValue):
        writer.append("MutableMap({")
        for index, (key, item) in enumerate(value._data.items()):
            if index:
                writer.append(", ")
            _write_stringify_value(key, writer, seen)
            writer.append(": ")
            _write_stringify_value(item, writer, seen)
        writer.append("})")
        return
    if isinstance(value, dict):
        writer.append("{")
        for index, (key, item) in enumerate(value.items()):
            if index:
                writer.append(", ")
            _write_stringify_value(key, writer, seen)
            writer.append(": ")
            _write_stringify_value(item, writer, seen)
        writer.append("}")
        return
    if isinstance(value, ConstructorValue):
        if not value.fields:
            writer.append(value.constructor)
            return
        writer.append(value.constructor)
        writer.append("(")
        for index, (key, field_value) in enumerate(value.fields.items()):
            if index:
                writer.append(", ")
            writer.append(f"{key}: ")
            _write_stringify_value(field_value, writer, seen)
        writer.append(")")
        return
    if isinstance(value, _FUNCTION_VALUES) or callable(value):
        writer.append("<function>")
        return
    writer.append(_scalar_text(value))


# =============================================================================
# Array Helpers
# =============================================================================


def builtin_array_fill(arr: ArrayValue, value: Any) -> None:
    if not isinstance(arr, ArrayValue):
        raise RuntimeError("array_fill expects array")
    for i in range(len(arr)):
        arr[i] = copy_value(value)
    return None


def builtin_array_copy(arr: ArrayValue) -> ArrayValue:
    if not isinstance(arr, ArrayValue):
        raise RuntimeError("array_copy expects array")
    return ArrayValue([copy_value(item) for item in arr._elements])


# =============================================================================
# MutableMap Builtins
# =============================================================================


def builtin_mutable_map_new() -> MutableMapValue:
    return MutableMapValue()


def builtin_mutable_map_set(
    m: MutableMapValue,
    key: Any,
    value: Any,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> None:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_set expects MutableMap")
    _require_hashable("mutable_map_set", key, "key")
    if key not in m._data:
        limit = _effective_max_collection_size(max_collection_size)
        _check_collection_size("MutableMap", len(m._data) + 1, limit)
    m._data[copy_value(key)] = copy_value(value)
    return None


def builtin_mutable_map_get(m: MutableMapValue, key: Any) -> ConstructorValue:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_get expects MutableMap")
    if key in m._data:
        return ConstructorValue("Some", {"value": m._data[key]})
    return ConstructorValue("None", {})


def builtin_mutable_map_contains(m: MutableMapValue, key: Any) -> bool:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_contains expects MutableMap")
    return key in m._data


def builtin_mutable_map_delete(m: MutableMapValue, key: Any) -> None:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_delete expects MutableMap")
    m._data.pop(key, None)
    return None


def builtin_mutable_map_is_empty(m: MutableMapValue) -> bool:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_is_empty expects MutableMap")
    return not m._data


def builtin_mutable_map_size(m: MutableMapValue) -> int:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_size expects MutableMap")
    return len(m._data)


def builtin_mutable_map_keys(m: MutableMapValue) -> list[Any]:
    if not isinstance(m, MutableMapValue):
        raise RuntimeError("mutable_map_keys expects MutableMap")
    return list(m._data.keys())


# =============================================================================
# Vec Builtins
# =============================================================================


def builtin_vec_new() -> VecValue:
    return VecValue()


def builtin_vec_push(
    v: VecValue, item: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> None:
    if not isinstance(v, VecValue):
        raise RuntimeError("vec_push expects Vec")
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("Vec", len(v) + 1, limit)
    v._elements.append(copy_value(item))
    return None


def builtin_vec_get(v: VecValue, index: int) -> Any:
    if not isinstance(v, VecValue):
        raise RuntimeError("vec_get expects Vec")
    if not isinstance(index, int):
        raise RuntimeError("vec_get index must be integer")
    if index < 0 or index >= len(v):
        raise RuntimeError(
            f"vec_get index {_scalar_text(index)} out of bounds (length {len(v)})"
        )
    return v._elements[index]


def builtin_vec_set(v: VecValue, index: int, value: Any) -> None:
    if not isinstance(v, VecValue):
        raise RuntimeError("vec_set expects Vec")
    if not isinstance(index, int):
        raise RuntimeError("vec_set index must be integer")
    if index < 0 or index >= len(v):
        raise RuntimeError(
            f"vec_set index {_scalar_text(index)} out of bounds (length {len(v)})"
        )
    v._elements[index] = copy_value(value)
    return None


def builtin_vec_length(v: VecValue) -> int:
    if not isinstance(v, VecValue):
        raise RuntimeError("vec_length expects Vec")
    return len(v)


def builtin_vec_pop(v: VecValue) -> ConstructorValue:
    if not isinstance(v, VecValue):
        raise RuntimeError("vec_pop expects Vec")
    if len(v) == 0:
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": v._elements.pop()})


def builtin_vec_to_list(v: VecValue) -> list[Any]:
    if not isinstance(v, VecValue):
        raise RuntimeError("vec_to_list expects Vec")
    return list(v._elements)


def builtin_vec_from_list(lst: list[Any]) -> VecValue:
    if not isinstance(lst, list):
        raise RuntimeError("vec_from_list expects list")
    v = VecValue()
    object.__setattr__(v, "_elements", [copy_value(item) for item in lst])
    return v


# =============================================================================
# Set Builtins
# =============================================================================


def builtin_set_new() -> SetValue:
    return SetValue()


def _require_hashable(name: str, value: Any, label: str = "value") -> None:
    try:
        hash(value)
    except TypeError:
        raise RuntimeError(
            f"{name} {label} must be hashable, got {type(value).__name__}"
        )


def builtin_set_from_list(
    lst: list[Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> SetValue:
    if not isinstance(lst, list):
        raise RuntimeError("set_from_list expects list")
    s = SetValue()
    for item in lst:
        _require_hashable("set_from_list", item, "items")
    data = {copy_value(item) for item in lst}
    limit = _effective_max_collection_size(max_collection_size)
    if len(data) > limit:
        raise RuntimeLimitError(
            f"Set size exceeds limit ({len(data)} > {limit})", limit="collection size"
        )
    object.__setattr__(s, "_data", data)
    return s


def builtin_set_add(
    s: SetValue, item: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> None:
    if not isinstance(s, SetValue):
        raise RuntimeError("set_add expects Set")
    _require_hashable("set_add", item)
    if item not in s._data:
        limit = _effective_max_collection_size(max_collection_size)
        _check_collection_size("Set", len(s._data) + 1, limit)
    s._data.add(copy_value(item))
    return None


def builtin_set_remove(s: SetValue, item: Any) -> None:
    if not isinstance(s, SetValue):
        raise RuntimeError("set_remove expects Set")
    _require_hashable("set_remove", item)
    s._data.discard(item)
    return None


def builtin_set_contains(s: SetValue, item: Any) -> bool:
    if not isinstance(s, SetValue):
        raise RuntimeError("set_contains expects Set")
    _require_hashable("set_contains", item)
    return item in s._data


def builtin_set_is_empty(s: SetValue) -> bool:
    if not isinstance(s, SetValue):
        raise RuntimeError("set_is_empty expects Set")
    return not s._data


def builtin_set_size(s: SetValue) -> int:
    if not isinstance(s, SetValue):
        raise RuntimeError("set_size expects Set")
    return len(s._data)


def builtin_set_to_list(s: SetValue) -> list[Any]:
    if not isinstance(s, SetValue):
        raise RuntimeError("set_to_list expects Set")
    return sorted(s._data, key=_geno_sort_key)


def builtin_set_union(
    a: SetValue, b: SetValue, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> SetValue:
    if not isinstance(a, SetValue) or not isinstance(b, SetValue):
        raise RuntimeError("set_union expects two Sets")
    data = a._data | b._data
    limit = _effective_max_collection_size(max_collection_size)
    if len(data) > limit:
        raise RuntimeLimitError(
            f"Set size exceeds limit ({len(data)} > {limit})", limit="collection size"
        )
    result = SetValue()
    object.__setattr__(result, "_data", data)
    return result


def builtin_set_intersection(a: SetValue, b: SetValue) -> SetValue:
    if not isinstance(a, SetValue) or not isinstance(b, SetValue):
        raise RuntimeError("set_intersection expects two Sets")
    result = SetValue()
    object.__setattr__(result, "_data", a._data & b._data)
    return result


# =============================================================================
# Graphics Builtins (stubs for interpreter mode)
# =============================================================================


def builtin_clear_screen(color: Any) -> None:
    """No-op in interpreter mode."""
    return None


def builtin_draw_rect(x: Any, y: Any, w: Any, h: Any, color: Any) -> None:
    """No-op in interpreter mode."""
    return None


def builtin_draw_rect_outline(x: Any, y: Any, w: Any, h: Any, color: Any) -> None:
    """No-op in interpreter mode."""
    return None


def builtin_draw_circle(x: Any, y: Any, radius: Any, color: Any) -> None:
    """No-op in interpreter mode."""
    return None


def builtin_draw_line(x1: Any, y1: Any, x2: Any, y2: Any, color: Any) -> None:
    """No-op in interpreter mode."""
    return None


def builtin_draw_text(text: Any, x: Any, y: Any, size: Any, color: Any) -> None:
    """No-op in interpreter mode."""
    return None


def builtin_screen_width() -> int:
    """Returns default canvas width in interpreter mode."""
    return 800


def builtin_screen_height() -> int:
    """Returns default canvas height in interpreter mode."""
    return 600


# =============================================================================
# Input Builtins (stubs for interpreter mode)
# =============================================================================


def builtin_is_key_down(key: str) -> bool:
    """Always returns false in interpreter mode."""
    return False


def builtin_is_key_pressed(key: str) -> bool:
    """Always returns false in interpreter mode."""
    return False


# =============================================================================
# Mouse Input Builtins (stubs for interpreter mode)
# =============================================================================


def builtin_mouse_x() -> int:
    """Always returns 0 in interpreter mode."""
    return 0


def builtin_mouse_y() -> int:
    """Always returns 0 in interpreter mode."""
    return 0


def builtin_is_mouse_down() -> bool:
    """Always returns false in interpreter mode."""
    return False


def builtin_is_mouse_clicked() -> bool:
    """Always returns false in interpreter mode."""
    return False


# =============================================================================
# Text Input Builtins (stubs for interpreter mode)
# =============================================================================


def builtin_get_text_input() -> str:
    """Always returns empty string in interpreter mode."""
    return ""


def builtin_clear_text_input() -> None:
    """No-op in interpreter mode."""
    return None


# =============================================================================
# Regex Builtins (capability-gated: --cap regex)
# =============================================================================


_MAX_REGEX_PATTERN_LEN = 1000
_MAX_REGEX_TEXT_LEN = 10_000
_MAX_REGEX_REPEAT = _MAX_REGEX_TEXT_LEN
_MAX_REGEX_GROUP_DEPTH = 128
_BACKREF_RE = re.compile(r"\\[1-9]|\(\?P=[A-Za-z_][A-Za-z0-9_]*\)")
# Why the validator refuses a construct; the JavaScript runtime says the same.
_REGEX_DIFFERS = (
    "is not supported, because Python and JavaScript may read it differently"
)
_REGEX_TOO_SLOW = "is not supported, because matching could take too long"

_PORTABLE_REGEX_LITERAL_ESCAPES = frozenset(r"\.^$|?*+()[]{}")
_PORTABLE_REGEX_CLASS_ESCAPES = frozenset(r"\^-]")


def _is_ascii_regex_digit(character: str) -> bool:
    return "0" <= character <= "9"


def _regex_group_depth_exceeds_limit(pattern: str) -> bool:
    """Check nesting iteratively before recursive regex safety scans."""
    depth = 0
    in_class = False
    i = 0
    while i < len(pattern):
        character = pattern[i]
        if character == "\\":
            i += 2
            continue
        if character == "[" and not in_class:
            in_class = True
        elif character == "]" and in_class:
            in_class = False
        elif not in_class and character == "(":
            depth += 1
            if depth > _MAX_REGEX_GROUP_DEPTH:
                return True
        elif not in_class and character == ")" and depth:
            depth -= 1
        i += 1
    return False


def _portable_regex_quantifier_end(pattern: str, start: int) -> int | None:
    """Return the end of a bounded portable quantifier, or ``None``."""
    i = start + 1
    lower_start = i
    while i < len(pattern) and _is_ascii_regex_digit(pattern[i]):
        i += 1
    if i == lower_start:
        return None
    lower = int(pattern[lower_start:i])
    upper: int | None = lower
    if i < len(pattern) and pattern[i] == ",":
        i += 1
        upper_start = i
        while i < len(pattern) and _is_ascii_regex_digit(pattern[i]):
            i += 1
        upper = int(pattern[upper_start:i]) if i > upper_start else None
    if i >= len(pattern) or pattern[i] != "}":
        return None
    if lower > _MAX_REGEX_REPEAT or (
        upper is not None and (upper > _MAX_REGEX_REPEAT or lower > upper)
    ):
        return None
    end = i + 1
    if end < len(pattern) and pattern[end] == "?":
        end += 1
    return end


def _unsupported_regex_construct(pattern: str) -> str | None:
    """Name a construct whose meaning differs across the Python and JS engines."""
    i = 0
    in_class = False
    class_start = 0
    open_groups = 0
    repeatable = False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            if i + 1 >= len(pattern):
                return "a '\\' at the end of the pattern escapes nothing"
            escaped = pattern[i + 1]
            if in_class and escaped not in _PORTABLE_REGEX_CLASS_ESCAPES:
                return (
                    f"'\\{escaped}' in a character class {_REGEX_DIFFERS}; "
                    "only \\ ^ - ] can be escaped there"
                )
            if not in_class and escaped not in _PORTABLE_REGEX_LITERAL_ESCAPES:
                return (
                    f"'\\{escaped}' {_REGEX_DIFFERS}; escape only "
                    "\\ . ^ $ | ? * + ( ) [ ] { } and write a character class "
                    "such as [0-9] for a set of characters"
                )
            repeatable = True
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
                for low, high in _REGEX_CLASS_ITEM_RE.findall(pattern, class_start, i):
                    if high and low[-1] > high[-1]:
                        return (
                            f"'{low}-{high}' in a character class is not supported, "
                            "because the range runs backwards"
                        )
            i += 1
            continue
        has_operand = repeatable
        repeatable = ch not in "^|("
        if ch == "[":
            member = i + 1
            if member < len(pattern) and pattern[member] == "^":
                member += 1
            if member < len(pattern) and pattern[member] == "]":
                return (
                    f"'{pattern[i : member + 1]}' {_REGEX_DIFFERS}; "
                    "write '\\]' for a ']' in a character class"
                )
            in_class = True
            class_start = member
        elif ch in "].$}":
            return f"'{ch}' {_REGEX_DIFFERS}; write '\\{ch}' for the character itself"
        elif ch == "|":
            if (
                i == 0
                or i + 1 == len(pattern)
                or pattern[i - 1] in "(|"
                or pattern[i + 1] in ")|"
            ):
                return (
                    "'|' directly after '(' or '|', directly before ')' or '|', or "
                    "at an end of the pattern is not supported, because an "
                    "alternative may not be empty"
                )
        elif ch in "*+?{":
            end: int | None = i + (2 if pattern[i + 1 : i + 2] == "?" else 1)
            if ch == "{":
                end = _portable_regex_quantifier_end(pattern, i)
            if end is None:
                return (
                    "'{' must start a count such as {2}, {2,} or {2,5} of at most "
                    f"{_MAX_REGEX_REPEAT}; write '\\{{' for the character itself"
                )
            if not has_operand:
                return (
                    f"'{pattern[i:end]}' has nothing before it to repeat; "
                    f"write '\\{ch}' for the character itself"
                )
            # Python 3.11 reads a second quantifier as possessive (`a{2}+`);
            # Python 3.10 and JavaScript refuse it.
            if end < len(pattern) and pattern[end] in "*+?{":
                return (
                    f"'{pattern[i : end + 1]}' {_REGEX_DIFFERS}; "
                    "a quantifier cannot follow another"
                )
            repeatable = False
            i = end
            continue
        elif ch == "(":
            if pattern[i + 1 : i + 2] == "?":
                return f"'(?' {_REGEX_DIFFERS}; only plain groups '(...)' are supported"
            if pattern[i + 1 : i + 2] == ")":
                return "'()' is not supported, because an empty group matches nothing"
            open_groups += 1
        elif ch == ")":
            if not open_groups:
                return "')' has no opening '('; write '\\)' for the character itself"
            open_groups -= 1
        i += 1
    if in_class:
        return "'[' has no closing ']'; write '\\[' for the character itself"
    if open_groups:
        return "'(' has no closing ')'; write '\\(' for the character itself"
    return None


def _count_variable_regex_quantifiers(pattern: str) -> int:
    """Count variable quantifiers without interpreting escaped/class text."""
    count = 0
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            class_end = _regex_char_class_end(pattern, i)
            if class_end is None:
                return count
            i = class_end + 1
            continue
        if ch in ("*", "+", "?"):
            count += 1
            i += 1
            if i < len(pattern) and pattern[i] == "?":
                i += 1
            continue
        if ch == "{" and i + 1 < len(pattern) and _is_ascii_regex_digit(pattern[i + 1]):
            end = i + 2
            while end < len(pattern) and _is_ascii_regex_digit(pattern[end]):
                end += 1
            if end < len(pattern) and pattern[end] == ",":
                end += 1
                while end < len(pattern) and _is_ascii_regex_digit(pattern[end]):
                    end += 1
                if end < len(pattern) and pattern[end] == "}":
                    count += 1
                    i = end + 1
                    if i < len(pattern) and pattern[i] == "?":
                        i += 1
                    continue
        i += 1
    return count


def _count_regex_alternation_sites(pattern: str) -> int:
    """Count distinct nesting levels that contain alternation."""
    sites: set[int] = set()
    stack = [0]
    next_group = 1
    i = 0
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "[":
            class_end = _regex_char_class_end(pattern, i)
            if class_end is None:
                return len(sites)
            i = class_end + 1
            continue
        if pattern[i] == "(":
            stack.append(next_group)
            next_group += 1
        elif pattern[i] == ")" and len(stack) > 1:
            stack.pop()
        elif pattern[i] == "|":
            sites.add(stack[-1])
        i += 1
    return len(sites)


def _nested_quantifier(pattern: str) -> str | None:
    """Find a quantified group that contains inner quantifiers (ReDoS risk).

    Handles arbitrary nesting depth — e.g. ``((a+))+`` is caught even
    though the inner ``+`` is two levels deep.
    """
    n = len(pattern)
    i = 0
    while i < n:
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == ")":
            # Check if this ')' is followed by a quantifier
            j = i + 1
            while j < n and pattern[j] in (" ", "\t"):
                j += 1
            if j < n and pattern[j] in ("+", "*", "?", "{"):
                # Walk backwards to find the matching '('
                depth = 1
                k = i - 1
                while k >= 0 and depth > 0:
                    if pattern[k] == ")" and (k == 0 or pattern[k - 1] != "\\"):
                        depth += 1
                    elif pattern[k] == "(" and (k == 0 or pattern[k - 1] != "\\"):
                        depth -= 1
                    k -= 1
                group_start = k + 2  # first char after '('
                group = pattern[group_start - 1 : i + 1]
                # Scan interior for any unescaped quantifier
                m = group_start
                while m < i:
                    if pattern[m] == "\\":
                        m += 2
                        continue
                    if pattern[m] in ("+", "*"):
                        return group
                    if pattern[m] == "?" and m > group_start and pattern[m - 1] != "(":
                        return group
                    if (
                        pattern[m] == "{"
                        and m + 1 < i
                        and _is_ascii_regex_digit(pattern[m + 1])
                    ):
                        return group
                    m += 1
        i += 1
    return None


def _repeated_alternation(pattern: str) -> str | None:
    """Conservatively find alternation anywhere inside a repeated group.

    Source-level branch comparison is not sufficient because equivalent atoms can
    be spelled differently (for example ``a`` and ``[a]``). Repeated alternation
    is therefore outside Geno's safe regex subset, even when branches appear
    distinct.
    """

    n = len(pattern)
    i = 0
    while i < n:
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "[":
            i += 1
            while i < n:
                if pattern[i] == "\\":
                    i += 2
                    continue
                if pattern[i] == "]":
                    i += 1
                    break
                i += 1
            continue
        if pattern[i] != "(":
            i += 1
            continue

        group_start = i
        depth = 1
        has_alternation = False
        in_char_class = False
        j = i + 1
        while j < n and depth > 0:
            ch = pattern[j]
            if ch == "\\":
                j += 2
                continue
            if in_char_class:
                if ch == "]":
                    in_char_class = False
                j += 1
                continue
            if ch == "[":
                in_char_class = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            elif ch == "|":
                has_alternation = True
            j += 1

        if depth != 0:
            return None

        quant_idx = j + 1
        while quant_idx < n and pattern[quant_idx] in (" ", "\t"):
            quant_idx += 1
        if (
            has_alternation
            and quant_idx < n
            and pattern[quant_idx] in ("+", "*", "?", "{")
        ):
            return pattern[group_start : j + 1]

        # Continue inside this group so a quantified nested group is checked even
        # when its parent group is not itself repeated.
        i = group_start + 1

    return None


def _regex_char_class_end(pattern: str, start: int) -> int | None:
    i = start + 1
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "]":
            return i
        i += 1
    return None


def _regex_group_end(pattern: str, start: int) -> int | None:
    depth = 1
    i = start + 1
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "[":
            class_end = _regex_char_class_end(pattern, i)
            if class_end is None:
                return None
            i = class_end + 1
            continue
        if pattern[i] == "(":
            depth += 1
        elif pattern[i] == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _regex_quantifier_end(
    pattern: str, start: int
) -> tuple[int, bool, bool, bool] | None:
    if start >= len(pattern):
        return None
    if pattern[start] in ("*", "+", "?"):
        marker = pattern[start]
        end = start + 1
        if end < len(pattern) and pattern[end] == "?":
            end += 1
        return end, True, True, marker == "+"
    if pattern[start] != "{" or start + 1 >= len(pattern):
        return None

    i = start + 1
    while i < len(pattern) and _is_ascii_regex_digit(pattern[i]):
        i += 1
    has_comma = i < len(pattern) and pattern[i] == ","
    minimum_text = pattern[start + 1 : i].lstrip("0")
    maximum_text = minimum_text
    if has_comma:
        i += 1
        maximum_start = i
        while i < len(pattern) and _is_ascii_regex_digit(pattern[i]):
            i += 1
        maximum_text = pattern[maximum_start:i].lstrip("0")
    if i >= len(pattern) or pattern[i] != "}":
        return None
    end = i + 1
    if end < len(pattern) and pattern[end] == "?":
        end += 1
    required = minimum_text not in ("", "0")
    can_consume = required or (has_comma and maximum_text != "0")
    return end, has_comma, can_consume, required


def _regex_char_class_key(pattern: str, start: int, end: int) -> tuple[str, str]:
    content = pattern[start + 1 : end]
    if len(content) == 1:
        return ("literal", content)
    if len(content) == 2 and content[0] == "\\":
        return ("literal", content[1])
    return ("class", content)


def _regex_quantified_atoms_overlap(
    left: tuple[str, str], right: tuple[str, str]
) -> bool:
    if left == right:
        return True
    if left == ("literal", ".") or right == ("literal", "."):
        return True
    return left[0] != "literal" or right[0] != "literal"


def _followed_regex_repeat(pattern: str) -> tuple[str, str] | None:
    """Find a variable repetition followed by a potentially overlapping atom.

    Even an unquantified or exact-count suffix can multiply backtracking work.
    """
    previous_key: tuple[str, str] | None = None
    previous_text = ""
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "|":
            previous_key = None
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= len(pattern):
                return None
            key = ("escape", pattern[i + 1])
            atom_end = i + 2
        elif ch == "[":
            class_end = _regex_char_class_end(pattern, i)
            if class_end is None:
                return None
            key = _regex_char_class_key(pattern, i, class_end)
            atom_end = class_end + 1
        elif ch == "(":
            group_end = _regex_group_end(pattern, i)
            if group_end is None:
                return None
            followed = _followed_regex_repeat(pattern[i + 1 : group_end])
            if followed is not None:
                return followed
            key = ("group", pattern[i + 1 : group_end])
            atom_end = group_end + 1
        elif ch in (")", "^", "$"):
            i += 1
            continue
        else:
            key = ("literal", ch)
            atom_end = i + 1

        quantifier = _regex_quantifier_end(pattern, atom_end)
        if quantifier is None:
            quantifier_end = atom_end
            is_ambiguous = False
            can_consume = True
            required = True
        else:
            quantifier_end, is_ambiguous, can_consume, required = quantifier
        if (
            previous_key is not None
            and can_consume
            and _regex_quantified_atoms_overlap(previous_key, key)
        ):
            return previous_text, pattern[i:quantifier_end]
        if previous_key is not None and required:
            previous_key = None
        if is_ambiguous and can_consume:
            previous_key = key
            previous_text = pattern[i:quantifier_end]
        i = quantifier_end

    return None


def _has_regex_alternation_with_quantifier(pattern: str) -> bool:
    has_alternation = False
    has_quantifier = False
    i = 0
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "[":
            i = _regex_char_class_end(pattern, i) or len(pattern)
        elif pattern[i] == "|":
            has_alternation = True
        elif pattern[i] in "^*+?{":
            has_quantifier = True
        i += 1
    return has_alternation and has_quantifier


def _validate_regex_pattern(pattern: str, func_name: str) -> None:
    if not isinstance(pattern, str):
        raise RuntimeError(f"{func_name}: pattern must be a string")
    if len(pattern) > _MAX_REGEX_PATTERN_LEN:
        raise RuntimeError(
            f"{func_name}: pattern too long (max {_MAX_REGEX_PATTERN_LEN} chars)"
        )
    backreference = _BACKREF_RE.search(pattern)
    if backreference:
        raise RuntimeError(
            f"{func_name}: the backreference '{backreference.group()}' {_REGEX_TOO_SLOW}"
        )
    if _regex_group_depth_exceeds_limit(pattern):
        raise RuntimeError(
            f"{func_name}: group nesting too deep (max {_MAX_REGEX_GROUP_DEPTH})"
        )
    problem = _unsupported_regex_construct(pattern)
    if problem is not None:
        raise RuntimeError(f"{func_name}: {problem}")
    repeated = _nested_quantifier(pattern)
    if repeated is not None:
        raise RuntimeError(
            f"{func_name}: repeating '{repeated}', which has a quantifier inside, "
            f"{_REGEX_TOO_SLOW}"
        )
    repeated = _repeated_alternation(pattern)
    if repeated is not None:
        raise RuntimeError(
            f"{func_name}: repeating '{repeated}', which has '|' inside, "
            f"{_REGEX_TOO_SLOW}"
        )
    followed = _followed_regex_repeat(pattern)
    if followed is not None:
        raise RuntimeError(
            f"{func_name}: '{followed[1]}' after '{followed[0]}' {_REGEX_TOO_SLOW}; "
            "a repeated part must end the pattern or its group, unless it and the "
            "next part are different plain characters, as in 'a*b'"
        )
    if _count_variable_regex_quantifiers(pattern) > 1:
        raise RuntimeError(
            f"{func_name}: more than one variable quantifier "
            f"(*, +, ?, {{m,}} or {{m,n}}) {_REGEX_TOO_SLOW}"
        )
    if _count_regex_alternation_sites(pattern) > 1:
        raise RuntimeError(f"{func_name}: '|' in more than one place {_REGEX_TOO_SLOW}")
    if _has_regex_alternation_with_quantifier(pattern):
        raise RuntimeError(
            f"{func_name}: '|' together with '^' or a quantifier {_REGEX_TOO_SLOW}"
        )


def _validate_regex_text(text: str, func_name: str, arg_name: str = "text") -> None:
    if not isinstance(text, str):
        raise RuntimeError(f"{func_name}: {arg_name} must be a string")
    if len(text) > _MAX_REGEX_TEXT_LEN:
        raise RuntimeError(
            f"{func_name}: {arg_name} too long (max {_MAX_REGEX_TEXT_LEN} chars)"
        )


# `re` prints a FutureWarning, with the host's source line, for a class member
# it may one day read as a set operator: `[[a]`, `[a&&b]`, `[a--b]`.
_REGEX_SET_WARNING_RE = re.compile(r"\[\^?\[|--|&&|~~|\|\|")
_REGEX_CLASS_RE = re.compile(r"\\.|(\[\^?)((?:\\.|[^\\\]])*)\]", re.DOTALL)
_REGEX_CLASS_ITEM_RE = re.compile(r"(\\.|.)(?:-(\\.|.))?", re.DOTALL)


def _compile_regex(pattern: str) -> Any:
    """Compile a validated pattern, escaping class members `re` warns about."""

    def member(text: str) -> str:
        return "\\" + text if text in ("[", "-", "&", "~", "|") else text

    def item(match: Any) -> str:
        low, high = match.groups()
        return member(low) if high is None else f"{member(low)}-{member(high)}"

    def char_class(match: Any) -> str:
        start, members = match.groups()
        if start is None:
            return str(match.group())
        return f"{start}{_REGEX_CLASS_ITEM_RE.sub(item, members)}]"

    if _REGEX_SET_WARNING_RE.search(pattern):
        pattern = _REGEX_CLASS_RE.sub(char_class, pattern)
    return re.compile(pattern)


def builtin_regex_match(pattern: str, text: str) -> ConstructorValue:
    """Return first match or None."""
    _validate_regex_pattern(pattern, "regex_match")
    _validate_regex_text(text, "regex_match")
    try:
        m = _compile_regex(pattern).search(text)
    except (re.error, OverflowError) as e:
        raise RuntimeError(f"regex_match: invalid pattern: {e}")
    if m is None:
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": m.group()})


def builtin_regex_find_all(
    pattern: str, text: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[str]:
    """Return all matches."""
    _validate_regex_pattern(pattern, "regex_find_all")
    _validate_regex_text(text, "regex_find_all")
    limit = _effective_max_collection_size(max_collection_size)
    try:
        result: list[str] = []
        for match in _compile_regex(pattern).finditer(text):
            value = match.group()
            _check_result_string_size("regex_find_all", len(value), limit)
            _check_collection_size("List", len(result) + 1, limit)
            result.append(value)
        return result
    except (re.error, OverflowError) as e:
        raise RuntimeError(f"regex_find_all: invalid pattern: {e}")


def _expand_regex_replacement(
    replacement: str,
    match: Any,
    total_before: int,
    max_collection_size: int,
) -> tuple[str, int]:
    pieces: list[str] = []
    literal: list[str] = []
    added = 0

    def flush_literal() -> None:
        nonlocal added
        if not literal:
            return
        value = "".join(literal)
        _check_result_string_size(
            "regex_replace", total_before + added + len(value), max_collection_size
        )
        pieces.append(value)
        added += len(value)
        literal.clear()

    i = 0
    while i < len(replacement):
        if (
            replacement[i] == "\\"
            and i + 1 < len(replacement)
            and replacement[i + 1] in "123456789"
        ):
            flush_literal()
            end = i + 2
            while end < len(replacement) and _is_ascii_regex_digit(replacement[end]):
                end += 1
            group_text = replacement[i + 1 : end]
            max_group_text = str(len(match.groups()))
            if len(group_text) > len(max_group_text) or (
                len(group_text) == len(max_group_text) and group_text > max_group_text
            ):
                raise RuntimeError("regex_replace: invalid replacement group reference")
            group_index = int(group_text)
            try:
                value = match.group(group_index) or ""
            except IndexError as exc:
                raise RuntimeError(
                    "regex_replace: invalid replacement group reference"
                ) from exc
            _check_result_string_size(
                "regex_replace", total_before + added + len(value), max_collection_size
            )
            pieces.append(value)
            added += len(value)
            i = end
            continue
        literal.append(replacement[i])
        i += 1
    flush_literal()
    return "".join(pieces), added


def _bounded_regex_replace(
    pattern: str,
    replacement: str,
    text: str,
    max_collection_size: int,
) -> str:
    compiled = _compile_regex(pattern)
    pieces: list[str] = []
    total = 0
    last_end = 0
    for match in compiled.finditer(text):
        prefix_size = match.start() - last_end
        _check_result_string_size(
            "regex_replace", total + prefix_size, max_collection_size
        )
        expanded, expanded_size = _expand_regex_replacement(
            replacement,
            match,
            total + prefix_size,
            max_collection_size,
        )
        total += prefix_size + expanded_size
        pieces.append(text[last_end : match.start()])
        pieces.append(expanded)
        last_end = match.end()
    tail_size = len(text) - last_end
    _check_result_string_size("regex_replace", total + tail_size, max_collection_size)
    pieces.append(text[last_end:])
    return "".join(pieces)


def builtin_regex_replace(
    pattern: str,
    replacement: str,
    text: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Replace all matches."""
    _validate_regex_pattern(pattern, "regex_replace")
    _validate_regex_text(replacement, "regex_replace", "replacement")
    _validate_regex_text(text, "regex_replace")
    try:
        limit = _effective_max_collection_size(max_collection_size)
        return _bounded_regex_replace(pattern, replacement, text, limit)
    except (re.error, OverflowError) as e:
        raise RuntimeError(f"regex_replace: invalid pattern: {e}")


# =============================================================================
# JSON Builtins
# =============================================================================

_MAX_JSON_NESTING_DEPTH = 128


def _validate_json_nesting(text: str) -> None:
    """Reject excessive JSON nesting without relying on host recursion limits."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_JSON_NESTING_DEPTH:
                raise ValueError(
                    "json_parse: input nested too deeply "
                    f"(max {_MAX_JSON_NESTING_DEPTH})"
                )
        elif char in "]}" and depth:
            depth -= 1


def _python_to_json_value(
    obj: Any, limit: int | None = None, max_integer_bits: int | None = None
) -> ConstructorValue:
    """Convert a Python object (from json.loads) to a Geno JsonValue."""
    if obj is None:
        return ConstructorValue("JsonNull", {})
    if isinstance(obj, bool):
        return ConstructorValue("JsonBool", {"value": obj})
    if isinstance(obj, int):
        if max_integer_bits is not None and obj.bit_length() > max_integer_bits:
            raise RuntimeLimitError(
                f"Integer exceeds maximum size ({obj.bit_length()} bits)",
                limit="integer size",
            )
        return ConstructorValue("JsonInt", {"value": obj})
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("json_parse: non-finite JSON number")
        return ConstructorValue("JsonFloat", {"value": obj})
    if isinstance(obj, str):
        if limit is not None:
            _check_collection_size("String", len(obj), limit)
        return ConstructorValue("JsonString", {"value": obj})
    if isinstance(obj, list):
        if limit is not None:
            _check_collection_size("List", len(obj), limit)
        items = [_python_to_json_value(item, limit, max_integer_bits) for item in obj]
        return ConstructorValue("JsonArray", {"items": items})
    if isinstance(obj, dict):
        if limit is not None:
            _check_collection_size("Map", len(obj), limit)
        entries = [
            _python_to_json_value_entry(k, v, limit, max_integer_bits)
            for k, v in obj.items()
        ]
        return ConstructorValue("JsonObject", {"entries": entries})
    raise RuntimeError(f"json_parse: unsupported JSON value type: {type(obj).__name__}")


def _python_to_json_value_entry(
    key: str, value: Any, limit: int | None = None, max_integer_bits: int | None = None
) -> tuple[str, ConstructorValue]:
    """Convert a dict entry to a (String, JsonValue) tuple."""
    if limit is not None:
        _check_collection_size("String", len(key), limit)
    return (key, _python_to_json_value(value, limit, max_integer_bits))


def _json_value_to_python(
    value: Any,
    limit: int | None = None,
    memo: dict[int, tuple[Any, Any]] | None = None,
    *,
    keep_last: bool = False,
) -> Any:
    """Convert a Geno JsonValue back to a Python object for json.dumps.

    A subtree shared by reference converts once and stays shared in the result,
    so the work tracks the value's memory rather than its serialized size.
    """
    if memo is None:
        memo = {}
    if not isinstance(value, ConstructorValue):
        raise RuntimeError(
            f"json_stringify: expected JsonValue, got {type(value).__name__}"
        )
    tag = value.constructor
    if tag == "JsonNull":
        return None
    if tag == "JsonBool":
        return value.fields["value"]
    if tag == "JsonInt":
        return value.fields["value"]
    if tag == "JsonFloat":
        float_value = value.fields["value"]
        if not math.isfinite(float_value):
            raise RuntimeError("json_stringify: JsonFloat must be finite")
        return float_value
    if tag == "JsonString":
        if limit is not None:
            _check_collection_size("String", len(value.fields["value"]), limit)
        return value.fields["value"]
    if tag in ("JsonArray", "JsonObject"):
        cached = memo.get(id(value))
        if cached is not None:
            return cached[1]
    if tag == "JsonArray":
        items = value.fields["items"]
        if limit is not None:
            _check_collection_size("List", len(items), limit)
        converted = [
            _json_value_to_python(item, limit, memo, keep_last=keep_last)
            for item in items
        ]
        memo[id(value)] = (value, converted)
        return converted
    if tag == "JsonObject":
        entries = value.fields["entries"]
        if limit is not None:
            _check_collection_size("Map", len(entries), limit)
        result = {}
        entries = dict(entries).items() if keep_last else entries
        for entry in entries:
            key, val = entry
            if limit is not None and isinstance(key, str):
                _check_collection_size("String", len(key), limit)
            result[key] = _json_value_to_python(val, limit, memo, keep_last=keep_last)
        memo[id(value)] = (value, result)
        return result
    raise RuntimeError(f"json_stringify: unknown JsonValue constructor: {tag}")


# JSON.stringify ignores indentation past 10 spaces. Clamp to match, which also
# keeps the indent from multiplying the size of the output.
_JSON_MAX_INDENT = 10
# Size bound for anything the bounds do not model (including types json.dumps
# rejects); it forces the exact streaming path, which raises json's own error.
_JSON_SIZE_UNKNOWN = 1 << 62


def _json_size_bounds(
    obj: Any, pretty: bool, ensure_ascii: bool
) -> tuple[int, int, int, int]:
    """Bound the length of ``obj``'s JSON encoding without building it.

    Returns ``(min_chars, max_chars, lines, indent_units)``. At nesting depth
    ``d`` with indent width ``w`` the encoding is at least
    ``min_chars + w * (indent_units + d * lines)`` characters and at most the
    same with ``max_chars``. Only scalar text is inexact (string escapes and
    number digits).
    """
    # An escape is at most 6 characters; with ensure_ascii an astral character
    # becomes a 12-character surrogate pair.
    escape_width = 12 if ensure_ascii else 6
    if isinstance(obj, (list, dict)):
        return _json_container_bounds(obj, pretty, escape_width, {})
    # A scalar encodes the same at the top level as inside a compact list.
    min_chars, max_chars, _, _ = _json_container_bounds([obj], False, escape_width, {})
    return min_chars - 2, max_chars - 2, 0, 0


def _json_container_bounds(
    obj: list[Any] | dict[Any, Any],
    pretty: bool,
    escape_width: int,
    memo: dict[int, tuple[Any, tuple[int, int, int, int]]],
) -> tuple[int, int, int, int]:
    """``_json_size_bounds`` for a list or dict; shared subtrees measure once."""
    cached = memo.get(id(obj))
    if cached is not None:
        return cached[1]
    count = len(obj)
    if count == 0:
        bounds = (2, 2, 0, 0)
        memo[id(obj)] = (obj, bounds)
        return bounds
    # Brackets and commas, plus a newline before each item and the close.
    min_chars = max_chars = 2 + (count - 1) + (count + 1 if pretty else 0)
    lines = count + 1 if pretty else 0
    indent_units = count if pretty else 0
    children: Any = obj
    if isinstance(obj, dict):
        children = obj.values()
        separator = 2 if pretty else 1
        for key in obj:
            if type(key) is str:
                min_chars += len(key) + 2 + separator
                max_chars += len(key) * escape_width + 2 + separator
            else:
                max_chars += _JSON_SIZE_UNKNOWN
    # Scalars are measured inline: a call per item would dominate the cost.
    for child in children:
        kind = type(child)
        if kind is str:
            min_chars += len(child) + 2
            max_chars += len(child) * escape_width + 2
        elif kind is int:
            # Sign plus at most bit_length * log10(2) + 1 digits.
            min_chars += 1
            max_chars += child.bit_length() * 10 // 33 + 2
        elif kind is float:
            # repr is "0.0" to "-2.2250738585072014e-308".
            min_chars += 3
            max_chars += 24
        elif kind is bool or child is None:
            min_chars += 4
            max_chars += 5
        elif kind is list or kind is dict:
            child_min, child_max, child_lines, child_units = _json_container_bounds(
                child, pretty, escape_width, memo
            )
            min_chars += child_min
            max_chars += child_max
            # Children sit one level deeper than this container.
            lines += child_lines
            indent_units += child_units + child_lines
        else:
            max_chars += _JSON_SIZE_UNKNOWN
    bounds = (min_chars, max_chars, lines, indent_units)
    memo[id(obj)] = (obj, bounds)
    return bounds


# A UTF-16 surrogate code point. A Python str holds an astral character as one
# code point, so every surrogate in one is unpaired.
_LONE_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def require_utf8_text(func_name: str, text: str) -> None:
    """Reject text that has no UTF-8 encoding, before the host fails on it."""
    lone = _LONE_SURROGATE_RE.search(text)
    if lone is not None:
        raise RuntimeError(
            f"{func_name}: text contains the unpaired surrogate "
            f"U+{ord(lone.group()):04X}, which UTF-8 cannot encode"
        )


def _escape_lone_surrogates(text: str) -> str:
    """JSON *text* with each lone surrogate written as ``\\udxxx``.

    Copy of ``_geno_escape_lone_surrogates`` in geno/_runtime_support.py:
    well-formed ``JSON.stringify`` escapes an unpaired surrogate in lowercase
    hex, and ``json.dumps`` with ``ensure_ascii=False`` writes it as is.
    """
    if _LONE_SURROGATE_RE.search(text) is None:
        return text
    return _LONE_SURROGATE_RE.sub(
        lambda match: "\\u" + f"{ord(match.group()):04x}", text
    )


def _json_dumps_under_limit(
    func_name: str,
    obj: Any,
    max_collection_size: int,
    *,
    indent: int | None = None,
    ensure_ascii: bool = True,
) -> str:
    """``json.dumps`` that fails before building output over the size cap.

    A subtree shared by reference is written once per occurrence, so a small
    value can encode to an arbitrarily large string. Bound the size first and
    stream the encoding only when the bounds cannot decide. Without
    ``ensure_ascii`` a lone surrogate is escaped, as JavaScript does.
    """
    text = _json_dumps_bounded(
        func_name, obj, max_collection_size, indent, ensure_ascii
    )
    if ensure_ascii:
        return text
    escaped = _escape_lone_surrogates(text)
    if len(escaped) != len(text):
        _check_result_string_size(func_name, len(escaped), max_collection_size)
    return escaped


def _json_dumps_bounded(
    func_name: str,
    obj: Any,
    max_collection_size: int,
    indent: int | None,
    ensure_ascii: bool,
) -> str:
    """``_json_dumps_under_limit`` before lone surrogates are escaped."""
    import json

    try:
        return _json_dumps_with(
            json.JSONEncoder,
            func_name,
            obj,
            max_collection_size,
            indent,
            ensure_ascii,
        )
    except ValueError as error:
        if not is_int_digit_limit_error(error):
            raise
    # An Int with more digits than CPython writes: the shared encoder writes
    # every int in pieces, leaving the process-wide limit alone.
    from .json_encoding import GenoJSONEncoder

    return _json_dumps_with(
        GenoJSONEncoder, func_name, obj, max_collection_size, indent, ensure_ascii
    )


def _json_dumps_with(
    encoder_class: Any,
    func_name: str,
    obj: Any,
    max_collection_size: int,
    indent: int | None,
    ensure_ascii: bool,
) -> str:
    """``_json_dumps_bounded`` with the encoder class *encoder_class*."""
    import json

    limit = _effective_max_collection_size(max_collection_size)
    separators = (",", ":") if indent is None else (",", ": ")
    min_chars, max_chars, _, indent_units = _json_size_bounds(
        obj, indent is not None, ensure_ascii
    )
    indentation = (indent or 0) * indent_units
    if max_chars + indentation <= limit:
        return json.dumps(
            obj,
            cls=encoder_class,
            indent=indent,
            separators=separators,
            ensure_ascii=ensure_ascii,
            allow_nan=False,
        )
    _check_result_string_size(func_name, min_chars + indentation, max_collection_size)
    encoder = encoder_class(
        indent=indent,
        separators=separators,
        ensure_ascii=ensure_ascii,
        allow_nan=False,
    )
    writer = _StringifyWriter(func_name, limit)
    for chunk in encoder.iterencode(obj):
        writer.append(chunk)
    return writer.result()


def _reject_json_constant(name: str) -> None:
    raise ValueError(f"Invalid JSON constant: {name}")


def _json_int(text: str, max_integer_bits: int) -> int:
    """A JSON integer literal as an int, past CPython's digit limit too.

    A literal with more digits than any Int within *max_integer_bits* has is
    refused before any work: it is at least ``10 ** (n - 1)``, which needs
    more than ``3 * (n - 1)`` bits. The rest are read in pieces
    (``int_from_text``). ``_geno_json_int`` in geno/_runtime_support.py is
    the compiled copy.
    """
    if 3 * (len(text.lstrip("-")) - 1) >= max_integer_bits:
        raise RuntimeLimitError(
            f"Integer exceeds maximum size (more than {max_integer_bits} bits)",
            limit="integer size",
        )
    value = int_from_text(text)
    if value.bit_length() > max_integer_bits:
        raise RuntimeLimitError(
            f"Integer exceeds maximum size ({value.bit_length()} bits)",
            limit="integer size",
        )
    return value


def _json_error_text(error: Exception) -> str:
    """The text of a JSON parse error, the same on every Python version.

    Python 3.13 names a trailing comma where 3.12 reports the missing value.
    """
    import json

    if isinstance(error, json.JSONDecodeError):
        close, kind = {
            "Expecting value": ("]", "array"),
            "Expecting property name enclosed in double quotes": ("}", "object"),
        }.get(error.msg, ("", ""))
        before = error.doc[: error.pos].rstrip(" \t\n\r")
        if close and error.doc.startswith(close, error.pos) and before.endswith(","):
            message = f"Illegal trailing comma before end of {kind}"
            error = json.JSONDecodeError(message, error.doc, len(before) - 1)
    return str(error)


def builtin_json_parse(
    text: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
    max_integer_bits: int = 33_219,
) -> ConstructorValue:
    """Parse a JSON string into a JsonValue."""
    if not isinstance(text, str):
        raise RuntimeError("json_parse: text must be a string")
    import json

    limit = _effective_max_collection_size(max_collection_size)
    try:
        _validate_json_nesting(text)
        try:
            obj = json.loads(text, parse_constant=_reject_json_constant)
        except ValueError as error:
            if not is_int_digit_limit_error(error):
                raise
            # An integer literal past CPython's digit limit, as json_encode
            # writes a long Int: read the text again, every int in pieces.
            obj = json.loads(
                text,
                parse_constant=_reject_json_constant,
                parse_int=partial(_json_int, max_integer_bits=max_integer_bits),
            )
        value = _python_to_json_value(obj, limit, max_integer_bits)
    except (ValueError, RecursionError) as e:
        return ConstructorValue("Err", {"error": _json_error_text(e)})
    return ConstructorValue("Ok", {"value": value})


def builtin_json_stringify(
    value: Any,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
    _keep_last: bool = False,
) -> str:
    """Convert a JsonValue to a JSON string."""
    limit = _effective_max_collection_size(max_collection_size)
    obj = _json_value_to_python(value, limit, keep_last=_keep_last)
    return _json_dumps_under_limit("json_stringify", obj, max_collection_size)


def builtin_json_stringify_pretty(
    value: Any,
    indent: Any,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
    _keep_last: bool = False,
) -> str:
    """Pretty-print a JsonValue. ``indent <= 0`` returns compact form.

    Indents above 10 print as 10, matching JavaScript's JSON.stringify.
    Object key ordering preserves JsonObject insertion order.
    """
    if not isinstance(indent, int) or isinstance(indent, bool):
        raise RuntimeError("json_stringify_pretty: indent must be Int")
    limit = _effective_max_collection_size(max_collection_size)
    obj = _json_value_to_python(value, limit, keep_last=_keep_last)
    return _json_dumps_under_limit(
        "json_stringify_pretty",
        obj,
        max_collection_size,
        indent=min(indent, _JSON_MAX_INDENT) if indent > 0 else None,
        ensure_ascii=False,
    )


def _geno_value_to_python(
    value: Any,
    limit: int | None = None,
    memo: dict[int, tuple[Any, Any]] | None = None,
) -> Any:
    """Convert any Geno value to a Python object for JSON serialization.

    Like ``_json_value_to_python``, shared subtrees convert once.
    """
    if memo is None:
        memo = {}
    cached = memo.get(id(value))
    if cached is not None:
        return cached[1]
    converted = _convert_geno_value_for_json(value, limit, memo)
    if isinstance(value, (ConstructorValue, dict, list, tuple)):
        memo[id(value)] = (value, converted)
    return converted


def _json_key_text(key: Any) -> str:
    """The JSON object key for a Map key: its display text, unless a scalar."""
    if isinstance(key, (str, bool, int, float)):
        return _scalar_text(key)
    return format_value(key)


def _convert_geno_value_for_json(
    value: Any, limit: int | None, memo: dict[int, tuple[Any, Any]]
) -> Any:
    if isinstance(value, ConstructorValue):
        tag = value.constructor
        # JsonValue constructors
        if tag in (
            "JsonNull",
            "JsonBool",
            "JsonInt",
            "JsonFloat",
            "JsonString",
            "JsonArray",
            "JsonObject",
        ):
            return _json_value_to_python(value, limit, memo)
        # Option
        if tag == "None":
            return None
        if tag == "Some":
            return _geno_value_to_python(value.fields["value"], limit, memo)
        # Ok/Err
        if tag == "Ok":
            return _geno_value_to_python(value.fields["value"], limit, memo)
        if tag == "Err":
            return {"error": _geno_value_to_python(value.fields["error"], limit, memo)}
        # Generic ADT: serialize as {"_tag": ..., ...fields}
        result = {"_tag": tag}
        for k, v in value.fields.items():
            result[k] = _geno_value_to_python(v, limit, memo)
        if limit is not None:
            _check_collection_size("Map", len(result), limit)
        return result
    if isinstance(value, (ArrayValue, MutableMapValue, VecValue, SetValue, bytes)):
        return format_value(value)
    if isinstance(value, dict):
        if limit is not None:
            _check_collection_size("Map", len(value), limit)
        return {
            _json_key_text(k): _geno_value_to_python(v, limit, memo)
            for k, v in value.items()
        }
    if value == ():  # Unit
        return None
    if isinstance(value, (list, tuple)):
        if limit is not None:
            kind = "Tuple" if isinstance(value, tuple) else "List"
            _check_collection_size(kind, len(value), limit)
        return [_geno_value_to_python(item, limit, memo) for item in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RuntimeError("json_to_string: Float must be finite")
        return value
    if isinstance(value, str):
        if limit is not None:
            _check_collection_size("String", len(value), limit)
        return value
    if value is None:
        return None
    return format_value(value)


def builtin_json_to_string(
    value: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> str:
    """Convert any Geno value to a JSON string."""
    limit = _effective_max_collection_size(max_collection_size)
    obj = _geno_value_to_python(value, limit)
    return _json_dumps_under_limit("json_to_string", obj, max_collection_size)


# =============================================================================
# Environment Variable Builtins (capability-gated: --cap env)
# =============================================================================


def _check_csv_field(func_name: str, field: str, limit: int) -> str:
    _check_result_string_size(func_name, len(field), limit)
    return field


def _check_csv_row(func_name: str, row: list[str], limit: int) -> list[str]:
    _check_collection_size("List", len(row), limit)
    return [_check_csv_field(func_name, field, limit) for field in row]


_CSV_UNQUOTED_RE = re.compile(r"[^,\r\n]*")


def _csv_rows(text: str) -> Iterator[list[str]]:
    """Yield the rows of *text* as Python's ``csv.reader`` splits them.

    ``csv.reader`` itself limits a field to 131,072 characters, a setting
    shared by the whole host process, and rejects NUL on Python 3.10.
    """
    pos, end = 0, len(text)
    row: list[str] = []
    while pos < end:
        parts: list[str] = []
        quoted = text[pos] == '"'
        if quoted:
            pos += 1
            while True:
                quote = text.find('"', pos)
                if quote < 0:
                    parts.append(text[pos:])
                    pos = end
                    break
                parts.append(text[pos:quote])
                pos = quote + 1
                if text[pos : pos + 1] != '"':
                    break
                parts.append('"')
                pos += 1
        rest = _CSV_UNQUOTED_RE.match(text, pos)
        assert rest is not None  # the pattern matches the empty string
        parts.append(rest.group())
        pos = rest.end()
        separator = text[pos : pos + 1]
        if row or quoted or parts != [""] or separator == ",":
            row.append("".join(parts))
        if separator == ",":
            pos += 1
            if pos < end and text[pos] not in "\r\n":
                continue
            row.append("")
        pos += 2 if text.startswith("\r\n", pos) else 1
        yield row
        row = []


def builtin_csv_parse(
    text: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[list[str]]:
    """Parse CSV text into a list of rows (each row is a list of strings)."""
    if not isinstance(text, str):
        raise RuntimeError("csv_parse: text must be a string")
    limit = _effective_max_collection_size(max_collection_size)
    rows: list[list[str]] = []
    for row in _csv_rows(text):
        _check_collection_size("List", len(rows) + 1, limit)
        rows.append(_check_csv_row("csv_parse", row, limit))
    return rows


def _csv_header_row_to_map(
    headers: list[str], row: list[str], func_name: str, limit: int
) -> dict[str, str]:
    checked: dict[str, str] = {}
    for index, key in enumerate(headers):
        _check_csv_field(func_name, key, limit)
        value = row[index] if index < len(row) else ""
        _check_csv_field(func_name, value, limit)
        if key not in checked:
            _check_collection_size("Map", len(checked) + 1, limit)
        checked[key] = value
    return checked


def builtin_csv_parse_with_headers(
    text: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[dict[str, str]]:
    """Parse CSV with first row as headers, returning list of maps."""
    if not isinstance(text, str):
        raise RuntimeError("csv_parse_with_headers: text must be a string")
    reader = _csv_rows(text)
    limit = _effective_max_collection_size(max_collection_size)
    headers = next(reader, None)
    if headers is None:
        return []

    rows: list[dict[str, str]] = []
    for row in reader:
        _check_collection_size("List", len(rows) + 1, limit)
        rows.append(
            _csv_header_row_to_map(headers, row, "csv_parse_with_headers", limit)
        )
    return rows


def _require_toml_json_value(value: Any) -> None:
    """Reject the TOML values a ``JsonValue`` cannot hold."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("toml_parse: nan and inf are not supported")
        elif not isinstance(item, (str, int)):
            raise ValueError("toml_parse: dates and times are not supported")


def builtin_toml_parse(
    text: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ConstructorValue:
    """Parse a TOML string into a JsonValue."""
    if not isinstance(text, str):
        raise RuntimeError("toml_parse: text must be a string")
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ImportError:
            return ConstructorValue(
                "Err",
                {
                    "error": "TOML parsing not available (install tomli for Python <3.11)"
                },
            )
    try:
        obj = tomllib.loads(text)
        _require_toml_json_value(obj)
        limit = _effective_max_collection_size(max_collection_size)
        return ConstructorValue("Ok", {"value": _python_to_json_value(obj, limit)})
    except ValueError as e:
        return ConstructorValue("Err", {"error": str(e)})
    except RecursionError:
        return ConstructorValue("Err", {"error": "toml_parse: input nested too deeply"})


def builtin_env_get(
    name: str, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ConstructorValue:
    """Return the value of an environment variable, or None if unset."""
    if not isinstance(name, str):
        raise RuntimeError("env_get: name must be a string")
    value = os.environ.get(name)
    if value is None:
        return ConstructorValue("None", {})
    _check_result_string_size("env_get", len(value), max_collection_size)
    return ConstructorValue("Some", {"value": value})


def builtin_env_get_or(
    name: str,
    default: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Return the value of an environment variable, or a default if unset."""
    if not isinstance(name, str):
        raise RuntimeError("env_get_or: name must be a string")
    if not isinstance(default, str):
        raise RuntimeError("env_get_or: default must be a string")
    result = os.environ.get(name, default)
    _check_result_string_size("env_get_or", len(result), max_collection_size)
    return result


def builtin_cli_args(
    *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[str]:
    """Return command-line arguments passed after '--' to the program."""
    limit = _effective_max_collection_size(max_collection_size)
    env_args = os.environ.get("GENO_CLI_ARGS")
    if env_args is not None:
        import json

        try:
            parsed = json.loads(env_args)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"cli_args: invalid GENO_CLI_ARGS JSON: {exc}") from exc
        if not isinstance(parsed, list) or not all(
            isinstance(arg, str) for arg in parsed
        ):
            raise RuntimeError(
                "cli_args: GENO_CLI_ARGS must be a JSON array of strings"
            )
        _check_collection_size("List", len(parsed), limit)
        for arg in parsed:
            _check_collection_size("String", len(arg), limit)
        return parsed

    import sys

    argv = sys.argv
    if "--" in argv:
        idx = argv.index("--")
        result = list(argv[idx + 1 :])
        _check_collection_size("List", len(result), limit)
        for arg in result:
            _check_collection_size("String", len(arg), limit)
        return result
    return []


# =============================================================================
# Collection Builtins
# =============================================================================


def builtin_zip(list1: list[Any], list2: list[Any]) -> list[tuple[Any, Any]]:
    """Combine two lists pairwise into a list of tuples."""
    _require_list("zip", list1)
    _require_list("zip", list2)
    return [(a, b) for a, b in zip(list1, list2)]


def builtin_enumerate(lst: list[Any]) -> list[tuple[int, Any]]:
    """Return a list of (index, element) tuples."""
    _require_list("enumerate", lst)
    return [(i, v) for i, v in enumerate(lst)]


def builtin_flat_map(
    lst: list[Any],
    fn: Callable[..., Any],
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> list[Any]:
    """Map a function over a list and flatten the results."""
    _require_list("flat_map", lst)
    limit = _effective_max_collection_size(max_collection_size)
    result: list[Any] = []
    for item in lst:
        mapped = fn(item)
        if not isinstance(mapped, list):
            raise RuntimeError("flat_map: function must return a list")
        _check_collection_size("List", len(result) + len(mapped), limit)
        result.extend(mapped)
    return result


# =============================================================================
# String Builtins (extended)
# =============================================================================


def builtin_string_trim(text: str) -> str:
    """Trim whitespace from both ends (stdlib wrapper)."""
    _require_str("string_trim", text, "text")
    return text.strip()


def builtin_string_trim_start(text: str) -> str:
    """Remove leading whitespace from a string."""
    _require_str("string_trim_start", text, "text")
    return text.lstrip()


def builtin_string_trim_end(text: str) -> str:
    """Remove trailing whitespace from a string."""
    _require_str("string_trim_end", text, "text")
    return text.rstrip()


def builtin_string_pad_left(
    text: str,
    width: int,
    fill_char: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Pad a string on the left to the given width."""
    _require_str("string_pad_left", text, "text")
    _require_int("string_pad_left", width, "width")
    _require_str("string_pad_left", fill_char, "fill_char")
    if len(fill_char) != 1:
        raise RuntimeError("string_pad_left: fill_char must be a single character")
    _check_result_string_size(
        "string_pad_left", max(len(text), width), max_collection_size
    )
    return text.rjust(width, fill_char)


def builtin_string_pad_right(
    text: str,
    width: int,
    fill_char: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Pad a string on the right to the given width."""
    _require_str("string_pad_right", text, "text")
    _require_int("string_pad_right", width, "width")
    _require_str("string_pad_right", fill_char, "fill_char")
    if len(fill_char) != 1:
        raise RuntimeError("string_pad_right: fill_char must be a single character")
    _check_result_string_size(
        "string_pad_right", max(len(text), width), max_collection_size
    )
    return text.ljust(width, fill_char)


def builtin_string_char_at(text: str, index: int) -> str:
    """Get the character at the given index, or empty string if out of bounds."""
    _require_str("string_char_at", text, "text")
    _require_int("string_char_at", index, "index")
    if index < 0 or index >= len(text):
        return ""
    return text[index]


def builtin_string_index_of(text: str, sub: str) -> ConstructorValue:
    """The index of the first occurrence of a substring, or None."""
    _require_str("string_index_of", text, "text")
    _require_str("string_index_of", sub, "substring")
    return _index_option(text.find(sub))


def builtin_string_last_index_of(text: str, sub: str) -> ConstructorValue:
    """The index of the last occurrence of a substring, or None."""
    _require_str("string_last_index_of", text, "text")
    _require_str("string_last_index_of", sub, "substring")
    return _index_option(text.rfind(sub))


_ASCII_WHITESPACE = " \t\n\r\f\v"


def _ascii_test(name: str, text: str, allowed: str) -> bool:
    _require_str(name, text)
    return bool(text) and all(char in allowed for char in text)


_DIGITS = "0123456789"
_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LOWER = "abcdefghijklmnopqrstuvwxyz"


def builtin_string_is_empty(text: str) -> bool:
    _require_str("string_is_empty", text)
    return text == ""


def builtin_string_reverse(text: str) -> str:
    _require_str("string_reverse", text)
    return text[::-1]


def builtin_string_lines(text: str) -> list[str]:
    """The lines of ``text``: split at line breaks, without a final empty one."""
    _require_str("string_lines", text)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def builtin_string_words(text: str) -> list[str]:
    """The words of ``text``: split at runs of ASCII whitespace."""
    _require_str("string_words", text)
    spaced = "".join(" " if char in _ASCII_WHITESPACE else char for char in text)
    return [word for word in spaced.split(" ") if word]


def builtin_string_is_digit(text: str) -> bool:
    return _ascii_test("string_is_digit", text, _DIGITS)


def builtin_string_is_alpha(text: str) -> bool:
    return _ascii_test("string_is_alpha", text, _UPPER + _LOWER)


def builtin_string_is_alphanumeric(text: str) -> bool:
    return _ascii_test("string_is_alphanumeric", text, _UPPER + _LOWER + _DIGITS)


def builtin_string_is_whitespace(text: str) -> bool:
    return _ascii_test("string_is_whitespace", text, _ASCII_WHITESPACE)


def builtin_string_is_upper(text: str) -> bool:
    return _ascii_test("string_is_upper", text, _UPPER)


def builtin_string_is_lower(text: str) -> bool:
    return _ascii_test("string_is_lower", text, _LOWER)


def _index_option(index: int) -> ConstructorValue:
    from .values import ConstructorValue

    if index < 0:
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": index})


def builtin_string_repeat(
    text: str, count: int, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> str:
    """Repeat a string (stdlib wrapper)."""
    _require_str("string_repeat", text, "text")
    _require_int("string_repeat", count, "count")
    if count < 0:
        raise RuntimeError("string_repeat: count must be non-negative")
    limit = _effective_max_collection_size(max_collection_size)
    if len(text) * count > limit:
        raise RuntimeLimitError(
            "string_repeat: result would exceed collection size limit "
            f"({_scalar_text(len(text) * count)} > {limit})",
            limit="collection size",
        )
    return text * count


def builtin_string_substring(text: str, start: int, stop: int) -> str:
    """Substring extraction (stdlib wrapper)."""
    _require_str("string_substring", text, "text")
    _require_int("string_substring", start, "start")
    _require_int("string_substring", stop, "stop")
    start = max(0, start)
    stop = min(len(text), stop)
    return text[start:stop]


def builtin_string_split(
    text: str,
    delimiter: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> list[str]:
    """Split a string by delimiter (stdlib wrapper)."""
    _require_str("string_split", text, "text")
    _require_str("string_split", delimiter, "delimiter")
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size(
        "List", _split_result_count("string_split", text, delimiter), limit
    )
    return text.split(delimiter)


def builtin_string_join(
    parts: list[Any],
    separator: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Join a list of strings with a separator (stdlib wrapper)."""
    _require_list("string_join", parts)
    _require_str("string_join", separator, "separator")
    return _join_strings_under_limit(
        "string_join", parts, separator, max_collection_size
    )


def builtin_string_replace(
    text: str,
    old: str,
    new: str,
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> str:
    """Replace all occurrences of old with new (stdlib wrapper)."""
    _require_str("string_replace", text, "text")
    _require_str("string_replace", old, "old")
    _require_str("string_replace", new, "new")
    _check_result_string_size(
        "string_replace", _replace_result_size(text, old, new), max_collection_size
    )
    return text.replace(old, new)


def builtin_string_to_upper(text: str) -> str:
    """Convert string to uppercase (stdlib wrapper)."""
    _require_str("string_to_upper", text, "text")
    return text.upper()


def builtin_string_to_lower(text: str) -> str:
    """Convert string to lowercase (stdlib wrapper)."""
    _require_str("string_to_lower", text, "text")
    return text.lower()


def builtin_string_starts_with(text: str, prefix: str) -> bool:
    """Check if string starts with prefix (stdlib wrapper)."""
    _require_str("string_starts_with", text, "text")
    _require_str("string_starts_with", prefix, "prefix")
    return text.startswith(prefix)


def builtin_string_ends_with(text: str, suffix: str) -> bool:
    """Check if string ends with suffix (stdlib wrapper)."""
    _require_str("string_ends_with", text, "text")
    _require_str("string_ends_with", suffix, "suffix")
    return text.endswith(suffix)


def builtin_string_contains(text: str, substring: str) -> bool:
    """Check if string contains substring (stdlib wrapper)."""
    _require_str("string_contains", text, "text")
    _require_str("string_contains", substring, "substring")
    return substring in text


def builtin_string_split_once(text: str, delimiter: str) -> ConstructorValue:
    """Split string at first occurrence of delimiter (stdlib wrapper)."""
    _require_str("string_split_once", text, "text")
    _require_str("string_split_once", delimiter, "delimiter")
    if delimiter == "":
        raise RuntimeError("string_split_once: delimiter cannot be empty")
    if delimiter in text:
        parts = text.split(delimiter, 1)
        return ConstructorValue("Some", {"value": (parts[0], parts[1])})
    return ConstructorValue("None", {})


# =============================================================================
# List Builtins (stdlib wrappers)
# =============================================================================


def builtin_list_length(lst: list[Any]) -> int:
    """Return the length of a list (stdlib wrapper)."""
    _require_list("list_length", lst)
    return len(lst)


def builtin_list_map(lst: list[Any], func: Callable[..., Any]) -> list[Any]:
    """Apply a function to each element (stdlib wrapper)."""
    _require_list("list_map", lst)
    return [func(x) for x in lst]


def builtin_list_filter(lst: list[Any], pred: Callable[..., Any]) -> list[Any]:
    """Keep elements matching a predicate (stdlib wrapper)."""
    _require_list("list_filter", lst)
    return [x for x in lst if pred(x)]


# =============================================================================
# Map Builtins (stdlib wrappers)
# =============================================================================


def builtin_map_from_list(
    pairs: list[Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> dict[Any, Any]:
    """Build a map from a list of (key, value) pairs."""
    _require_list("map_from_list", pairs)
    limit = _effective_max_collection_size(max_collection_size)
    result: dict[Any, Any] = {}
    for pair in pairs:
        key, value = _require_pair("map_from_list", pair)
        if key not in result:
            _check_collection_size("Map", len(result) + 1, limit)
        result[key] = value
    return result


def builtin_map_merge(
    m1: dict[Any, Any],
    m2: dict[Any, Any],
    *,
    max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE,
) -> dict[Any, Any]:
    """Merge two maps, with m2 values taking precedence."""
    if not isinstance(m1, dict):
        raise RuntimeError(
            f"map_merge: first argument must be a map, got {type(m1).__name__}"
        )
    if not isinstance(m2, dict):
        raise RuntimeError(
            f"map_merge: second argument must be a map, got {type(m2).__name__}"
        )
    limit = _effective_max_collection_size(max_collection_size)
    merged_size = len(m1) + sum(1 for key in m2 if key not in m1)
    _check_collection_size("Map", merged_size, limit)
    result = dict(m1)
    result.update(m2)
    return result


def builtin_map_entries(
    m: dict[Any, Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[tuple[Any, Any]]:
    """Get all key-value pairs from a map as a list of (key, value) tuples."""
    if not isinstance(m, dict):
        raise RuntimeError(f"map_entries: expected map, got {type(m).__name__}")
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("List", len(m), limit)
    return [(k, v) for k, v in m.items()]


def _require_map(name: str, m: Any) -> None:
    if not isinstance(m, dict):
        raise RuntimeError(f"{name}: expected map, got {type(m).__name__}")


def builtin_map_is_empty(m: dict[Any, Any]) -> bool:
    _require_map("map_is_empty", m)
    return not m


def builtin_map_get_or(m: dict[Any, Any], key: Any, default: Any) -> Any:
    """The value at ``key``, or ``default`` when the map has no such key."""
    _require_map("map_get_or", m)
    return m.get(key, default)


def builtin_map_size(m: dict[Any, Any]) -> int:
    """The number of entries in a map."""
    _require_map("map_size", m)
    return len(m)


def builtin_map_contains_key(m: dict[Any, Any], key: Any) -> bool:
    """Whether a map has an entry for *key*."""
    _require_map("map_contains_key", m)
    return key in m


def builtin_map_remove(m: dict[Any, Any], key: Any) -> dict[Any, Any]:
    """A copy of the map without *key*'s entry; the map itself is unchanged."""
    _require_map("map_remove", m)
    return {k: v for k, v in m.items() if k != key}


def builtin_map_keys(
    m: dict[Any, Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[Any]:
    """The keys of a map, in insertion order."""
    _require_map("map_keys", m)
    _check_collection_size(
        "List", len(m), _effective_max_collection_size(max_collection_size)
    )
    return list(m.keys())


def builtin_map_values(
    m: dict[Any, Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[Any]:
    """The values of a map, in key insertion order."""
    _require_map("map_values", m)
    _check_collection_size(
        "List", len(m), _effective_max_collection_size(max_collection_size)
    )
    return list(m.values())


def builtin_map_from_entries(
    entries: list[Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> dict[Any, Any]:
    """Build a map from a list of (key, value) pairs."""
    _require_list("map_from_entries", entries)
    limit = _effective_max_collection_size(max_collection_size)
    result: dict[Any, Any] = {}
    for entry in entries:
        key, value = _require_pair("map_from_entries", entry)
        if key not in result:
            _check_collection_size("Map", len(result) + 1, limit)
        result[key] = value
    return result


# =============================================================================
# List Builtins (stdlib wrappers)
# =============================================================================


def builtin_list_zip(xs: list[Any], ys: list[Any]) -> list[tuple[Any, Any]]:
    """Zip two lists together into a list of tuples."""
    return builtin_zip(xs, ys)


def builtin_list_enumerate(xs: list[Any]) -> list[tuple[int, Any]]:
    """Enumerate a list, returning a list of (index, element) tuples."""
    return builtin_enumerate(xs)


def builtin_list_all(xs: list[Any], pred: Callable[..., Any]) -> bool:
    """Check if all elements match a predicate."""
    _require_list("list_all", xs)
    return all(pred(x) for x in xs)


def builtin_list_flatten(
    xss: list[list[Any]], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[Any]:
    """Flatten a list of lists into a single list."""
    _require_list("list_flatten", xss)
    limit = _effective_max_collection_size(max_collection_size)
    result: list[Any] = []
    for xs in xss:
        if not isinstance(xs, list):
            raise RuntimeError("list_flatten: expected list of lists")
        _check_collection_size("List", len(result) + len(xs), limit)
        result.extend(xs)
    return result


def builtin_list_chunk(xs: list[Any], n: int) -> list[list[Any]]:
    """Split a list into chunks of size n."""
    _require_list("list_chunk", xs)
    _require_int("list_chunk", n, "n")
    if n <= 0:
        raise RuntimeError("list_chunk: chunk size must be positive")
    return [xs[i : i + n] for i in range(0, len(xs), n)]


def builtin_list_take(xs: list[Any], n: int) -> list[Any]:
    """Take the first n elements."""
    _require_list("list_take", xs)
    _require_int("list_take", n, "n")
    return xs[: max(0, n)]


def builtin_list_drop(xs: list[Any], n: int) -> list[Any]:
    """Drop the first n elements."""
    _require_list("list_drop", xs)
    _require_int("list_drop", n, "n")
    return xs[max(0, n) :]


def builtin_list_get(xs: list[Any], index: Any) -> ConstructorValue:
    """``Some(xs[index])`` when ``xs[index]`` is in range, otherwise None.

    A negative index counts from the end, as it does for ``xs[index]``.
    """
    _require_list("list_get", xs)
    from .values import ConstructorValue

    if isinstance(index, int) and not isinstance(index, bool):
        if -len(xs) <= index < len(xs):
            return ConstructorValue("Some", {"value": xs[index]})
    return ConstructorValue("None", {})


def builtin_list_first(xs: list[Any]) -> ConstructorValue:
    """The first element, or None for an empty list."""
    _require_list("list_first", xs)
    from .values import ConstructorValue

    if xs:
        return ConstructorValue("Some", {"value": xs[0]})
    return ConstructorValue("None", {})


def builtin_list_last(xs: list[Any]) -> ConstructorValue:
    """The last element, or None for an empty list."""
    _require_list("list_last", xs)
    from .values import ConstructorValue

    if xs:
        return ConstructorValue("Some", {"value": xs[-1]})
    return ConstructorValue("None", {})


def builtin_list_find(xs: list[Any], pred: Callable[..., Any]) -> ConstructorValue:
    """Find the first element matching a predicate, or None."""
    _require_list("list_find", xs)
    from .values import ConstructorValue

    for x in xs:
        if pred(x):
            return ConstructorValue("Some", {"value": x})
    return ConstructorValue("None", {})


def builtin_list_find_index(
    xs: list[Any], pred: Callable[..., Any]
) -> ConstructorValue:
    """Find the index of the first matching element, wrapped in Option."""
    _require_list("list_find_index", xs)
    from .values import ConstructorValue

    for i, x in enumerate(xs):
        if pred(x):
            return ConstructorValue("Some", {"value": i})
    return ConstructorValue("None", {})


def builtin_list_any(xs: list[Any], pred: Callable[..., Any]) -> bool:
    """Check if any element matches a predicate."""
    _require_list("list_any", xs)
    return any(pred(x) for x in xs)


def builtin_list_fold_right(xs: list[Any], init: Any, f: Callable[..., Any]) -> Any:
    """Fold a list from right to left."""
    _require_list("list_fold_right", xs)
    acc = init
    for x in reversed(xs):
        acc = f(x, acc)
    return acc


def builtin_list_intersperse(
    xs: list[Any], sep: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[Any]:
    """Insert a separator between each element."""
    _require_list("list_intersperse", xs)
    if not xs:
        return []
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("List", len(xs) * 2 - 1, limit)
    result = [xs[0]]
    for x in xs[1:]:
        result.append(sep)
        result.append(x)
    return result


def builtin_list_group_by(
    xs: list[Any], key_fn: Callable[..., Any]
) -> list[tuple[Any, list[Any]]]:
    """Group elements by a key function. Returns list of [key, [elements]] pairs."""
    _require_list("list_group_by", xs)
    groups: list[tuple[Any, list[Any]]] = []
    for x in xs:
        k = key_fn(x)
        for existing_key, items in groups:
            if existing_key == k:
                items.append(x)
                break
        else:
            groups.append((k, [x]))
    return groups


# =============================================================================
# Math Builtins (extended)
# =============================================================================


def builtin_math_min(a: Any, b: Any) -> Any:
    """Return the smaller of two numbers."""
    return _widen_mixed(min(a, b), a, b)


def builtin_math_max(a: Any, b: Any) -> Any:
    """Return the larger of two numbers."""
    return _widen_mixed(max(a, b), a, b)


def builtin_math_log(x: int | float) -> float:
    """Natural logarithm."""
    import math

    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_log: expected number, got {type(x).__name__}")
    if x <= 0:
        raise RuntimeError("math_log: argument must be positive")
    return math.log(x)


def builtin_math_sin(x: int | float) -> float:
    """Sine function (radians)."""
    import math

    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_sin: expected number, got {type(x).__name__}")
    if math.isinf(x):
        raise RuntimeError("math_sin: argument must be finite")
    return math.sin(x)


def builtin_math_cos(x: int | float) -> float:
    """Cosine function (radians)."""
    import math

    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_cos: expected number, got {type(x).__name__}")
    if math.isinf(x):
        raise RuntimeError("math_cos: argument must be finite")
    return math.cos(x)


def builtin_math_abs(x: int | float) -> int | float:
    """Absolute value (stdlib wrapper)."""
    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_abs: expected number, got {type(x).__name__}")
    return abs(x)


def builtin_math_clamp(value: Any, lo: Any, hi: Any) -> Any:
    """Clamp to range (stdlib wrapper)."""
    return max(lo, min(hi, value))


def builtin_math_floor(x: int | float) -> int:
    """Floor (stdlib wrapper)."""
    import math

    return _require_safe_js_int(math.floor(x), "math_floor result")


def builtin_math_ceil(x: int | float) -> int:
    """Ceil (stdlib wrapper)."""
    import math

    return _require_safe_js_int(math.ceil(x), "math_ceil result")


def builtin_math_round(x: int | float) -> int:
    """Round (stdlib wrapper)."""
    base = math.floor(x)
    rounded = base + (1 if x - base >= 0.5 else 0)
    return _require_safe_js_int(rounded, "math_round result")


def builtin_math_sqrt(x: int | float) -> float:
    """Square root (stdlib wrapper)."""
    import math

    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_sqrt: expected number, got {type(x).__name__}")
    if x < 0:
        raise RuntimeError("math_sqrt: argument must be non-negative")
    return math.sqrt(x)


def builtin_math_pi() -> float:
    """Return pi."""
    import math

    return math.pi


def builtin_math_e() -> float:
    """Return e."""
    import math

    return math.e


def builtin_math_random_int(lo: int, hi: int) -> int:
    """Random int in [lo, hi] (stdlib wrapper)."""
    import random

    if lo > hi:
        raise RuntimeError("math_random_int: lower bound must be <= upper bound")
    return random.randint(lo, hi)


def builtin_math_random_float() -> float:
    """Random float in [0, 1) (stdlib wrapper)."""
    import random

    return random.random()


# =============================================================================
# Result stdlib builtins
# =============================================================================


def builtin_result_unwrap_or(result: Any, default: Any) -> Any:
    """Return the Ok value, or default if Err."""
    from .values import ConstructorValue

    if isinstance(result, ConstructorValue):
        if result.constructor == "Ok":
            return result.fields["value"]
        return default
    raise RuntimeError(
        f"result_unwrap_or: expected Result, got {type(result).__name__}"
    )


def builtin_result_unwrap(result: Any) -> Any:
    """The Ok value; an Err panics with its error."""
    return _result_value_or_panic(result, "result_unwrap", "unwrap called on Err")


def builtin_result_expect(result: Any, message: Any) -> Any:
    """The Ok value; an Err panics with *message* and its error."""
    return _result_value_or_panic(result, "result_expect", message)


def _result_value_or_panic(result: Any, name: str, prefix: str) -> Any:
    from .diagnostics import ErrorCode
    from .values import ConstructorValue

    if isinstance(result, ConstructorValue):
        if result.constructor == "Ok":
            return result.fields["value"]
        if result.constructor == "Err":
            error = stringify_value(result.fields["error"])
            raise RuntimeError(f"{prefix}: {error}", error_code=ErrorCode.RUNTIME_PANIC)
    raise RuntimeError(f"{name}: expected Result, got {type(result).__name__}")


def builtin_option_expect(option: Any, message: Any) -> Any:
    """The Some value; None panics with *message*."""
    from .diagnostics import ErrorCode
    from .values import ConstructorValue

    if isinstance(option, ConstructorValue):
        if option.constructor == "Some":
            return option.fields["value"]
        if option.constructor == "None":
            raise RuntimeError(message, error_code=ErrorCode.RUNTIME_PANIC)
    raise RuntimeError(f"option_expect: expected Option, got {type(option).__name__}")


def builtin_result_is_ok(result: Any) -> bool:
    """True if Result is Ok."""
    from .values import ConstructorValue

    if isinstance(result, ConstructorValue):
        return bool(result.constructor == "Ok")
    raise RuntimeError(f"result_is_ok: expected Result, got {type(result).__name__}")


def builtin_result_is_err(result: Any) -> bool:
    """True if Result is Err."""
    from .values import ConstructorValue

    if isinstance(result, ConstructorValue):
        return bool(result.constructor == "Err")
    raise RuntimeError(f"result_is_err: expected Result, got {type(result).__name__}")


def builtin_result_to_option(result: Any) -> ConstructorValue:
    """Convert Ok(v) to Some(v), Err(_) to None."""
    from .values import ConstructorValue

    if isinstance(result, ConstructorValue):
        if result.constructor == "Ok":
            return ConstructorValue("Some", {"value": result.fields["value"]})
        return ConstructorValue("None", {})
    raise RuntimeError(
        f"result_to_option: expected Result, got {type(result).__name__}"
    )


# =============================================================================
# Option stdlib builtins
# =============================================================================


def builtin_option_unwrap_or(option: Any, default: Any) -> Any:
    """Return the Some value, or default if None."""
    from .values import ConstructorValue

    if isinstance(option, ConstructorValue):
        if option.constructor == "Some":
            return option.fields["value"]
        return default
    raise RuntimeError(
        f"option_unwrap_or: expected Option, got {type(option).__name__}"
    )


def builtin_option_is_some(option: Any) -> bool:
    """True if Option is Some."""
    from .values import ConstructorValue

    if isinstance(option, ConstructorValue):
        return bool(option.constructor == "Some")
    raise RuntimeError(f"option_is_some: expected Option, got {type(option).__name__}")


def builtin_option_is_none(option: Any) -> bool:
    """True if Option is None."""
    from .values import ConstructorValue

    if isinstance(option, ConstructorValue):
        return bool(option.constructor == "None")
    raise RuntimeError(f"option_is_none: expected Option, got {type(option).__name__}")


def builtin_option_flatten(option: Any) -> ConstructorValue:
    """Flatten Option[Option[T]] to Option[T]."""
    from .values import ConstructorValue

    if isinstance(option, ConstructorValue):
        if option.constructor == "Some":
            inner = option.fields["value"]
            if isinstance(inner, ConstructorValue) and inner.constructor in (
                "Some",
                "None",
            ):
                return inner
        return ConstructorValue("None", {})
    raise RuntimeError(f"option_flatten: expected Option, got {type(option).__name__}")


def builtin_option_to_result(option: Any, err: Any) -> ConstructorValue:
    """Convert Some(v) to Ok(v), None to Err(err)."""
    from .values import ConstructorValue

    if isinstance(option, ConstructorValue):
        if option.constructor == "Some":
            return ConstructorValue("Ok", {"value": option.fields["value"]})
        return ConstructorValue("Err", {"error": err})
    raise RuntimeError(
        f"option_to_result: expected Option, got {type(option).__name__}"
    )


# =============================================================================
# Path stdlib builtins
# =============================================================================


def builtin_path_join(base: str, child: str) -> str:
    """Join two path segments."""
    import posixpath

    return posixpath.join(base, child)


def builtin_path_parent(path: str) -> str:
    """Return the parent directory of a path."""
    import posixpath

    return posixpath.dirname(path)


def builtin_path_filename(path: str) -> str:
    """Return the filename portion of a path."""
    import posixpath

    return posixpath.basename(path)


def builtin_path_extension(path: str) -> str:
    """Return the file extension (including dot)."""
    import posixpath

    _, ext = posixpath.splitext(path)
    return ext


def builtin_path_is_absolute(path: str) -> bool:
    """Return whether a path is absolute, including canonical Windows paths."""
    import posixpath

    # Only ASCII drive letters count; str.isalpha() would also accept "é".
    return posixpath.isabs(path) or (
        len(path) >= 3
        and path[0] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        and path[1:3] == ":/"
    )


# =============================================================================
# DateTime stdlib builtins
# =============================================================================


def builtin_datetime_now() -> int:
    """Current Unix timestamp as Int."""
    return int(time.time())


def builtin_datetime_format(timestamp: int | float, fmt: str) -> str:
    """Format Unix timestamp to string."""
    return builtin_clock_format(timestamp, fmt)


def builtin_datetime_parse(text: str, fmt: str) -> ConstructorValue:
    """Parse date string to Unix timestamp (Option[Int])."""
    result = builtin_clock_parse(text, fmt)
    if isinstance(result, ConstructorValue) and result.constructor == "Some":
        return ConstructorValue("Some", {"value": int(result.fields["value"])})
    return result


def builtin_datetime_elapsed(start: int | float, end_time: int | float) -> int:
    """Difference in seconds between two timestamps."""
    if not isinstance(start, (int, float)):
        raise RuntimeError("datetime_elapsed: start must be a number")
    if not isinstance(end_time, (int, float)):
        raise RuntimeError("datetime_elapsed: end_time must be a number")
    return int(end_time) - int(start)


def builtin_http_respond(
    status: int, headers: list[Any], body: str
) -> ConstructorValue:
    """Construct an HttpResponse value."""
    return ConstructorValue(
        "HttpResponse",
        {"status": status, "body": body, "headers": headers},
    )


def builtin_clamp(
    value: int | float, min_val: int | float, max_val: int | float
) -> int | float:
    """Clamp a numeric value to a range."""
    if not isinstance(value, (int, float)):
        raise RuntimeError("clamp: value must be a number")
    if not isinstance(min_val, (int, float)):
        raise RuntimeError("clamp: min must be a number")
    if not isinstance(max_val, (int, float)):
        raise RuntimeError("clamp: max must be a number")
    result: int | float = _widen_mixed(
        max(min_val, min(max_val, value)), value, min_val, max_val
    )
    return result


# =============================================================================
# Bytes Operations (always available, immutable binary data)
# =============================================================================

_HEX_RE = re.compile(r"^[0-9a-fA-F]*$")
_BASE64_RE = re.compile(
    r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$"
)


def _require_bytes(func_name: str, value: Any) -> bytes:
    if not isinstance(value, bytes):
        raise RuntimeError(f"{func_name}: expected Bytes, got {type(value).__name__}")
    return value


def builtin_bytes_from_list(
    xs: list[Any], *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ConstructorValue:
    """Construct Bytes from List[Int] where each element is in 0..255."""
    _require_list("bytes_from_list", xs)
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("Bytes", len(xs), limit)
    out = bytearray(len(xs))
    for i, item in enumerate(xs):
        if isinstance(item, bool) or not isinstance(item, int):
            return ConstructorValue(
                "Err", {"error": f"bytes_from_list: element {i} must be Int"}
            )
        if item < 0 or item > 255:
            return ConstructorValue(
                "Err",
                {"error": (f"bytes_from_list: byte value {item} out of range 0..255")},
            )
        out[i] = item
    return ConstructorValue("Ok", {"value": bytes(out)})


def builtin_bytes_to_list(
    data: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> list[int]:
    """Convert Bytes into List[Int] of byte values 0..255."""
    raw = _require_bytes("bytes_to_list", data)
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("List", len(raw), limit)
    return list(raw)


def builtin_bytes_from_utf8(
    text: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> bytes:
    """Encode a String as UTF-8 Bytes."""
    if not isinstance(text, str):
        raise RuntimeError("bytes_from_utf8: text must be a string")
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("Bytes", len(text), limit)
    require_utf8_text("bytes_from_utf8", text)
    raw = text.encode("utf-8")
    _check_collection_size("Bytes", len(raw), limit)
    return raw


def builtin_bytes_to_utf8(
    data: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ConstructorValue:
    """Decode Bytes as strict UTF-8, returning Result[String, String]."""
    raw = _require_bytes("bytes_to_utf8", data)
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        # Fixed text, not the host decoder's message: the `Err` is a value
        # the program can observe, so it must match the JavaScript backend.
        return ConstructorValue(
            "Err", {"error": "bytes_to_utf8: invalid UTF-8 encoding"}
        )
    limit = _effective_max_collection_size(max_collection_size)
    _check_result_string_size("bytes_to_utf8", len(text), limit)
    return ConstructorValue("Ok", {"value": text})


def builtin_bytes_from_hex(
    text: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ConstructorValue:
    """Decode a hexadecimal string into Bytes."""
    if not isinstance(text, str):
        raise RuntimeError("bytes_from_hex: text must be a string")
    if len(text) % 2 != 0:
        return ConstructorValue(
            "Err", {"error": "bytes_from_hex: hex string must have even length"}
        )
    if not _HEX_RE.fullmatch(text):
        return ConstructorValue(
            "Err", {"error": "bytes_from_hex: invalid hex character"}
        )
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("Bytes", len(text) // 2, limit)
    return ConstructorValue("Ok", {"value": bytes.fromhex(text)})


def builtin_bytes_to_hex(
    data: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> str:
    """Encode Bytes as a lowercase hexadecimal string."""
    raw = _require_bytes("bytes_to_hex", data)
    limit = _effective_max_collection_size(max_collection_size)
    _check_result_string_size("bytes_to_hex", len(raw) * 2, limit)
    return raw.hex()


def builtin_bytes_from_base64(
    text: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> ConstructorValue:
    """Decode a strict standard RFC 4648 base64 string into Bytes."""
    import base64 as _base64

    if not isinstance(text, str):
        raise RuntimeError("bytes_from_base64: text must be a string")
    if not _BASE64_RE.fullmatch(text):
        return ConstructorValue(
            "Err", {"error": "bytes_from_base64: invalid base64 encoding"}
        )
    pad = 2 if text.endswith("==") else (1 if text.endswith("=") else 0)
    out_len = (len(text) // 4) * 3 - pad
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("Bytes", out_len, limit)
    raw = _base64.b64decode(text.encode("ascii"), validate=True)
    return ConstructorValue("Ok", {"value": raw})


def builtin_bytes_to_base64(
    data: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> str:
    """Encode Bytes as standard RFC 4648 base64."""
    import base64 as _base64

    raw = _require_bytes("bytes_to_base64", data)
    limit = _effective_max_collection_size(max_collection_size)
    out_len = ((len(raw) + 2) // 3) * 4
    _check_result_string_size("bytes_to_base64", out_len, limit)
    return _base64.b64encode(raw).decode("ascii")


def builtin_bytes_length(data: Any) -> int:
    """Return the number of bytes in Bytes."""
    return len(_require_bytes("bytes_length", data))


def builtin_bytes_slice(data: Any, start: Any, stop: Any) -> bytes:
    """Return a clamped slice of Bytes."""
    raw = _require_bytes("bytes_slice", data)
    if isinstance(start, bool) or not isinstance(start, int):
        raise RuntimeError("bytes_slice: start must be an integer")
    if isinstance(stop, bool) or not isinstance(stop, int):
        raise RuntimeError("bytes_slice: stop must be an integer")
    return raw[start:stop]


def builtin_bytes_concat(
    left: Any, right: Any, *, max_collection_size: int = DEFAULT_MAX_COLLECTION_SIZE
) -> bytes:
    """Concatenate two Bytes values."""
    lhs = _require_bytes("bytes_concat", left)
    rhs = _require_bytes("bytes_concat", right)
    limit = _effective_max_collection_size(max_collection_size)
    _check_collection_size("Bytes", len(lhs) + len(rhs), limit)
    return lhs + rhs
