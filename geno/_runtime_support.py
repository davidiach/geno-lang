"""
Geno Runtime Support
========================
Hand-maintained runtime prelude for compiled Python output.

Keep observable semantics aligned with builtins.py and
_js_runtime_support.js; cross-backend parity tests enforce that contract.
"""

import codecs as _runtime_codecs
import math
import posixpath as _runtime_posixpath
import random as _runtime_random
import re as _re
import time as _runtime_time
from dataclasses import dataclass
from dataclasses import fields as _dataclasses_fields
from dataclasses import replace as _dataclasses_replace
from functools import cmp_to_key
from typing import Any, Callable, Generic, TypeVar, cast
from typing import Optional as Optional
from typing import Union as Union

_builtin_zip: Callable[..., Any] = zip
_builtin_enumerate: Callable[..., Any] = enumerate
_builtin_min = min
_builtin_max = max
_GENO_OBJECT = ().__class__.__mro__[-1]
_GenoBytes: Any = b"".__class__
_GENO_MISSING = _GENO_OBJECT()
_DECIMAL_INT_RE = _re.compile(r"^-?[0-9]+$")
_MAX_SAFE_JS_INT = 2**53 - 1
_MIN_SAFE_JS_INT = -_MAX_SAFE_JS_INT


def _require_safe_js_int(value: int, context: str) -> int:
    if value < _MIN_SAFE_JS_INT or value > _MAX_SAFE_JS_INT:
        raise RuntimeError(f"{context} exceeds JavaScript safe integer range")
    if value.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({value.bit_length()} bits)")
    return value


def _require_int_bit_limit(value: int) -> int:
    if value.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({value.bit_length()} bits)")
    return value


def _require_int(name: str, value: Any, label: str) -> None:
    if not isinstance(value, int):
        raise RuntimeError(f"{name} {label} must be an integer")


def _require_str(name: str, value: Any, label: str | None = None) -> None:
    if not isinstance(value, str):
        if label:
            raise RuntimeError(
                f"{name} {label} must be a string, got {type(value).__name__}"
            )
        raise RuntimeError(f"{name} expects string, got {type(value).__name__}")


def _promote_int_to_float(value: Any) -> Any:
    """Materialise Geno's Int-to-Float compatibility in compiled output."""
    if type(value) is int:
        _require_int_bit_limit(value)
        return float(value)
    return value


def _promote_float_shape(value: Any, shape: Any, enclosing: Any = ()) -> Any:
    """Promote the Ints at the Float positions ``shape`` names (#137).

    ``shape`` comes from ``geno.float_promotion``; ``enclosing`` holds the
    shapes of the user types around it, outermost first.
    """
    if shape is None:
        return value
    if shape == "F":
        return _promote_int_to_float(value)
    kind = shape[0]
    if kind == "L" and isinstance(value, (list, _GenoArray)):
        # An array only gets here to be iterated over.
        return [_promote_float_shape(item, shape[1], enclosing) for item in value]
    if kind == "T" and isinstance(value, tuple):
        return tuple(
            _promote_float_shape(item, item_shape, enclosing)
            for item, item_shape in _builtin_zip(value, shape[1])
        )
    if kind == "M" and isinstance(value, dict):
        return {
            _promote_float_shape(key, shape[1], enclosing): _promote_float_shape(
                item, shape[2], enclosing
            )
            for key, item in value.items()
        }
    if kind == "O" and isinstance(value, Some):
        return Some(_promote_float_shape(value.value, shape[1], enclosing))
    if kind == "R" and isinstance(value, Ok):
        return Ok(_promote_float_shape(value.value, shape[1], enclosing))
    if kind == "R" and isinstance(value, Err):
        return Err(_promote_float_shape(value.error, shape[2], enclosing))
    if kind == "A":
        return _GenoAsync(_promote_awaited(value, shape[1], enclosing))
    if kind == "C":
        return _promote_function(value, shape, enclosing)
    if kind == "@":
        return _promote_fields(value, enclosing[shape[1]], enclosing[: shape[1]])
    if kind == "U":
        return _promote_fields(value, shape, enclosing)
    return value


async def _promote_awaited(value: Any, shape: Any, enclosing: Any) -> Any:
    return _promote_float_shape(await value, shape, enclosing)


def _promote_function(function: Any, shape: Any, enclosing: Any) -> Any:
    """*function* with its arguments and result promoted along ``shape``."""
    _kind, parameters, result = shape

    def promoted(*args: Any) -> Any:
        values = (
            _promote_float_shape(arg, parameter, enclosing)
            for arg, parameter in _builtin_zip(args, parameters)
        )
        return _promote_float_shape(function(*values), result, enclosing)

    return promoted


def _promote_fields(value: Any, shape: Any, enclosing: Any) -> Any:
    """Copy a value of a user type with its fields promoted along ``shape``.

    A field of the same type is followed without recursion: a linked list
    can be longer than the recursion limit.
    """
    parts = shape[1]
    if type(value).__name__ not in parts:
        return value
    itself = ("@", len(enclosing))
    enclosing = (*enclosing, shape)
    copy = _dataclasses_replace(value)
    pending = [copy]
    while pending:
        item = pending.pop()
        for name, part in parts[type(item).__name__]:
            field = _object_getattribute(item, name)
            if part != itself:
                field = _promote_float_shape(field, part, enclosing)
            elif type(field).__name__ in parts:
                field = _dataclasses_replace(field)
                pending += [field]
            _object_setattr(item, name, field)
    return copy


def _object_getattribute(obj: Any, name: str) -> Any:
    """Call object.__getattribute__ without relying on exposed builtins."""
    return _GENO_OBJECT.__getattribute__(obj, name)  # type: ignore[call-arg]


def _object_setattr(obj: Any, name: str, value: Any) -> None:
    """Call object.__setattr__ without relying on exposed builtins."""
    _GENO_OBJECT.__setattr__(obj, name, value)  # type: ignore[arg-type, call-arg]


class _SimpleNamespace:
    """Lightweight namespace for module-qualified access in compiled code."""

    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


T = TypeVar("T")
U = TypeVar("U")
K = TypeVar("K")
V = TypeVar("V")
E = TypeVar("E")


# Sentinels the prelude needs without calling ``object()`` or ``bytes()``:
# both are withheld from the sandbox on purpose (see BLOCKED_BUILTINS in
# geno/sandbox.py), and naming an unavailable builtin raises NameError
# mid-program.
class _GenoMissing:
    """Unique sentinel for "argument not supplied"."""

    __slots__ = ()


_GENO_MISSING = _GenoMissing()


class _GenoTailCall:
    """A self tail call's request for the next logical call (proposal 0022).

    A function whose tail calls need their own bindings runs each logical
    call as an inner function. That function returns one of these instead of
    calling itself, and the loop around it makes the call, so the stack does
    not grow. ``ensures`` is the returning call's postcondition check, when
    it has to wait for the result.
    """

    __slots__ = ("arguments", "ensures")

    def __init__(self, *arguments: Any) -> None:
        self.arguments = arguments


# The default ``object.__hash__`` is derived from identity. It keys the tables
# below and is never shown to a program, so it discloses nothing; ``id`` stays
# out of the sandbox.
_geno_object_any: Any = _GENO_OBJECT
_object_identity_hash: Callable[[Any], int] = _geno_object_any.__hash__


def _identity_find(
    table: dict[int, list[tuple[Any, Any]]], value: Any
) -> tuple[Any, Any] | None:
    """Return the ``(value, data)`` entry stored for this very object."""
    for entry in table.get(_object_identity_hash(value), ()):
        if entry[0] is value:
            return entry
    return None


def _identity_store(
    table: dict[int, list[tuple[Any, Any]]], value: Any, data: Any = None
) -> None:
    key = _object_identity_hash(value)
    table[key] = [*table.get(key, ()), (value, data)]


def _geno_enter(active: dict[int, list[tuple[Any, Any]]], value: Any) -> bool:
    """Mark *value* as being walked; False when it already is, in a cycle.

    *active* holds the containers around the one being walked. ``id`` is
    deliberately absent from the sandbox because it discloses memory
    addresses, so this is an identity table rather than a set of ids.
    """
    if _identity_find(active, value) is not None:
        return False
    _identity_store(active, value)
    return True


def _geno_leave(active: dict[int, list[tuple[Any, Any]]], value: Any) -> None:
    """Undo ``_geno_enter``, innermost container first."""
    active[_object_identity_hash(value)].pop()


def _geno_unwind(walk: Any) -> Any:
    """Run *walk*, a generator that yields a generator for each nested value.

    The ``yield`` gives what the nested generator returns. The generators that
    wait are kept in a list, so the walk of a linked value a hundred thousand
    nodes deep needs no more host stack than that of a flat one.
    """
    waiting: list[Any] = []
    result: Any = None
    while True:
        try:
            nested = walk.send(result)
        except StopIteration as done:
            result = done.value
            if not waiting:
                return result
            walk = waiting.pop()
        else:
            waiting.append(walk)
            walk, result = nested, None


# =============================================================================
# Geno-canonical value formatting
# =============================================================================


# Ends the items of a container in a sort key: below every kind, so that a
# container sorts before a longer one that starts with the same items.
_GENO_KEY_END = -1


def _geno_sort_key(value: Any) -> tuple[Any, ...]:
    """A key that orders values by kind and then by content.

    The key is flat: what a container holds follows it, up to
    ``_GENO_KEY_END``. So comparing two keys does not recurse in the host.
    """
    key: list[Any] = []
    if not _geno_leaf_key(value, key):
        _geno_unwind(_geno_container_key(value, key, {}))
    return tuple(key)


def _geno_leaf_key(value: Any, key: list[Any]) -> bool:
    """Add the key of a value that holds no other; False for a container."""
    if isinstance(value, _GENO_CONTAINERS):
        return False
    if value is None:
        key += [0]
    elif isinstance(value, bool):
        key += [1, value]
    elif isinstance(value, (int, float)):
        # nan sorts after every other number: nothing compares less or greater.
        key += [2, value] if value == value else [3]
    elif isinstance(value, str):
        key += [4, value]
    elif isinstance(value, _GenoBytes):
        key += [13, tuple(value)]
    else:
        key += [99, type(value).__name__, repr(value)]
    return True


def _geno_container_key(value: Any, key: list[Any], active: Any) -> Any:
    """Add the key of a container, as a walk for ``_geno_unwind``."""
    if isinstance(value, Constructor):
        constructor_name = type(value).__name__
        key += [6, "None" if constructor_name == "_None" else constructor_name]
        for name in value.__dataclass_fields__:
            item = _object_getattribute(value, name)
            if not _geno_leaf_key(item, key):
                yield _geno_container_key(item, key, active)
        key += [_GENO_KEY_END]
        return
    if not _geno_enter(active, value):
        key += [98, "cycle"]
        return
    if isinstance(value, (list, tuple, _GenoArray, _GenoVec)):
        items: Any = value
        if isinstance(value, tuple):
            key += [5]
        elif isinstance(value, list):
            key += [7]
        else:
            key += [8 if isinstance(value, _GenoArray) else 12]
            items = value._elements
        for item in items:
            if not _geno_leaf_key(item, key):
                yield _geno_container_key(item, key, active)
    else:
        # Each entry of a map or set sorts by a key of its own first.
        if isinstance(value, _GenoSet):
            key += [11]
            entries: list[Any] = [(item,) for item in value._data]
        elif isinstance(value, _GenoMutableMap):
            key += [9]
            entries = list(value._data.items())
        else:
            key += [10]
            entries = list(value.items())
        ordered = []
        for entry in entries:
            parts = []
            for item in entry:
                # The key of an only entry needs no buffer, which would be
                # copied once for each container around it.
                part = key if len(entries) == 1 else []
                if not _geno_leaf_key(item, part):
                    yield _geno_container_key(item, part, active)
                parts.append(part)
            ordered.append(parts)
        if len(ordered) > 1:
            ordered.sort(key=lambda parts: parts[0])
            for parts in ordered:
                for part in parts:
                    key += part
    key += [_GENO_KEY_END]
    _geno_leave(active, value)


def _geno_quote_string(value: str) -> str:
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
            parts += [escaped]
        elif ord(char) < 0x20 or "\ud800" <= char <= "\udfff":
            parts += [backslash + "u" + f"{ord(char):04x}"]
        else:
            parts += [char]
    parts += ['"']
    return "".join(parts)


def _geno_int_text(value: Any) -> str:
    """``str(value)`` for an Int of any size Geno allows.

    CPython 3.11+ refuses to write an int with more decimal digits than its
    ``int_max_str_digits`` setting (4,300 by default), but an Int reaches
    the integer size limit (about 10,000 digits by default). Past that
    setting the digits are written in pieces small enough for any value of
    it, and the setting is left alone. Copy of geno/values.py ``int_text``.
    """
    try:
        return str(value)
    except ValueError:
        pass
    if value < 0:
        return "-" + _geno_decimal_digits(-value)
    return _geno_decimal_digits(value)


def _geno_decimal_digits(value: int) -> str:
    """The digits of a non-negative int, by halving its decimal length."""
    # Under 1,000 bits (302 digits) is under CPython's lowest setting (640).
    if value.bit_length() < 1_000:
        return str(value)
    # 10**half has about half of value's digits (log10(2) is about 3/10).
    half = value.bit_length() * 3 // 20
    high, low = divmod(value, 10**half)
    return _geno_decimal_digits(high) + _geno_decimal_digits(low).zfill(half)


def _geno_scalar_text(value: Any) -> str:
    """``str(value)``, with an Int written in full past CPython's digit limit."""
    if type(value) is int:
        return _geno_int_text(value)
    try:
        return str(value)
    except ValueError as error:
        if not _geno_is_int_digit_limit_error(error):
            raise
    # A tuple (a Map key, say) holding such an Int.
    return _geno_repr_text(value)


def _geno_repr_text(value: Any) -> str:
    """``repr(value)``, with every Int in it written by ``_geno_int_text``."""
    try:
        return repr(value)
    except ValueError as error:
        if not _geno_is_int_digit_limit_error(error) or not isinstance(
            value, (int, tuple, list, dict)
        ):
            raise
    if isinstance(value, int):
        return _geno_int_text(value)
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                _geno_repr_text(key) + ": " + _geno_repr_text(item)
                for key, item in value.items()
            )
            + "}"
        )
    items = ", ".join(_geno_repr_text(item) for item in value)
    if isinstance(value, list):
        return "[" + items + "]"
    return "(" + items + ("," if len(value) == 1 else "") + ")"


def _geno_is_int_digit_limit_error(error: Any) -> bool:
    """Whether *error* is CPython refusing to write a long int in decimal."""
    return isinstance(error, ValueError) and "integer string conversion" in str(error)


def _geno_format(value: Any, *, _top_level: bool = True) -> str:
    """The text ``print`` shows for *value*."""
    if _top_level and type(value) is str:
        return value
    writer = _GenoText()
    writer.append = writer.parts.append
    writer.append_value(value, top_level=_top_level)
    return writer.finish()


# =============================================================================
# Constructor Base
# =============================================================================


@dataclass(frozen=True)
class Constructor:
    """Base class for algebraic data type constructors."""

    __slots__ = ()

    def __repr__(self) -> str:
        """Match interpreter's ConstructorValue repr: Name(field: val, ...)."""
        import dataclasses as _dc

        fields = _dc.fields(self)
        if not fields:
            return type(self).__name__
        field_strs = ", ".join(
            f"{f.name}: {_geno_repr_text(_object_getattribute(self, f.name))}"
            for f in fields
        )
        return f"{type(self).__name__}({field_strs})"


def _geno_nested_list(depth: int) -> list[Any]:
    nested: list[Any] = []
    for _ in range(depth):
        nested = [nested]
    return nested


_GENO_STACK_PROBE = _geno_nested_list(200)


def _geno_need_stack() -> None:
    """Raise ``RecursionError`` with fewer than 200 host calls left.

    Called where the limit was met, so that a caller further out goes on
    instead. Close to its limit CPython 3.13 keeps every object that is
    dropped until the stack unwinds, which for a long walk is all its memory.
    """
    repr(_GENO_STACK_PROBE)


def _geno_deep_equal(left: Any, right: Any) -> bool:
    """``left == right`` for a value nested past the host's recursion limit.

    The generated ``__eq__`` of a constructor comes here when its own
    comparison meets the limit. A pair of reference collections that is met
    again is taken as equal, which ends the walk of a cycle.
    """
    _geno_need_stack()
    pairs: list[tuple[Any, Any]] = [(left, right)]
    met: dict[int, list[tuple[Any, Any]]] = {}
    while pairs:
        a, b = pairs.pop()
        if a is b and type(a) is not float:
            continue
        if type(a) is not type(b) or not isinstance(a, _GENO_CONTAINERS):
            if a != b:
                return False
        elif isinstance(a, Constructor):
            pairs.extend(
                (_object_getattribute(a, name), _object_getattribute(b, name))
                for name in reversed(list(a.__dataclass_fields__))
            )
        elif isinstance(a, (list, tuple)):
            if len(a) != len(b):
                return False
            pairs.extend(_builtin_zip(a, b))
        elif isinstance(a, dict):
            if len(a) != len(b):
                return False
            for key, item in a.items():
                if key not in b:
                    return False
                pairs.append((item, b[key]))
        elif isinstance(a, _GenoSet):
            if a._data != b._data:
                return False
        else:
            if any(
                entry[0] is a and entry[1] is b
                for entry in met.get(_object_identity_hash(a), ())
            ):
                continue
            _identity_store(met, a, b)
            if isinstance(a, _GenoMutableMap):
                pairs.append((a._data, b._data))
            else:
                pairs.append((a._elements, b._elements))
    return True


class _GenoHashed:
    """Stands in a tuple for a part whose hash is already known."""

    __slots__ = ("code",)

    def __init__(self, code: int) -> None:
        self.code = code

    def __hash__(self) -> int:
        return self.code


def _geno_deep_hash(value: Any) -> int:
    """``hash(value)`` for a value nested past the host's recursion limit.

    Equal to what the generated ``__hash__`` of a constructor gives, which
    comes here when it meets the limit.
    """
    _geno_need_stack()
    # Each part after the value that holds it, the last part first. Backwards
    # that is every part before its holder, so the last hashes found are
    # those of the parts of the next value.
    order: list[Any] = []
    pending: list[Any] = [value]
    while pending:
        item = pending.pop()
        order.append(item)
        pending.extend(
            part
            for part in _geno_hashed_parts(item)
            if isinstance(part, (tuple, Constructor))
        )
    found: list[_GenoHashed] = []
    while order:
        parts = _geno_hashed_parts(order.pop())
        for index in range(len(parts) - 1, -1, -1):
            if isinstance(parts[index], (tuple, Constructor)):
                parts[index] = found.pop()
        found.append(_GenoHashed(hash(tuple(parts))))
    return found[0].code


def _geno_hashed_parts(value: Any) -> list[Any]:
    if isinstance(value, tuple):
        return list(value)
    return [_object_getattribute(value, name) for name in value.__dataclass_fields__]


_IMMUTABLE_COPY_TYPES = (int, float, str, bool, _GenoBytes, None.__class__)


def _geno_deepcopy(value: Any) -> Any:
    """Copy Geno value containers while preserving explicit reference types.

    Containers are made empty and filled from a list of those still to fill,
    so a value may nest deeper than the host's recursion limit.
    """
    imm = _IMMUTABLE_COPY_TYPES
    if isinstance(value, imm):
        return value
    memo: dict[int, list[tuple[Any, Any]]] = {}
    unfilled: list[tuple[Any, Any]] = []
    result = _geno_copy_shell(value, memo, unfilled)
    while unfilled:
        source, copied = unfilled.pop()
        if isinstance(source, list):
            copied.extend(
                item
                if isinstance(item, imm)
                else _geno_copy_shell(item, memo, unfilled)
                for item in source
            )
        elif isinstance(source, dict):
            for key, item in source.items():
                # A key is hashed here, so its copy is completed first.
                copied[key if isinstance(key, imm) else _geno_deepcopy(key)] = (
                    item
                    if isinstance(item, imm)
                    else _geno_copy_shell(item, memo, unfilled)
                )
        else:
            for name in source.__dataclass_fields__:
                item = _object_getattribute(source, name)
                _object_setattr(
                    copied,
                    name,
                    item
                    if isinstance(item, imm)
                    else _geno_copy_shell(item, memo, unfilled),
                )
    return result


def _geno_copy_shell(value: Any, memo: Any, unfilled: list[tuple[Any, Any]]) -> Any:
    """The copy of *value*, listed in *unfilled* while what it holds is missing."""
    found = _identity_find(memo, value)
    if found is not None:
        return found[1]
    copied: Any
    if isinstance(value, tuple):
        # Complete at once. A tuple directly in a tuple is part of its type,
        # so this recurses no deeper than a type is written.
        imm = _IMMUTABLE_COPY_TYPES
        copied = tuple(
            item if isinstance(item, imm) else _geno_copy_shell(item, memo, unfilled)
            for item in value
        )
        _identity_store(memo, value, copied)
        return copied
    if isinstance(value, list):
        copied = []
    elif isinstance(value, dict):
        copied = {}
    elif isinstance(value, Constructor):
        geno_object: Any = _GENO_OBJECT
        copied = geno_object.__new__(type(value))
    else:
        return value
    _identity_store(memo, value, copied)
    unfilled.append((value, copied))
    return copied


def _geno_unshared_part(value: Any) -> Any:
    """Copy one level of a value-type container that is about to be written."""
    if isinstance(value, Constructor):
        geno_object: Any = _GENO_OBJECT
        copied_constructor = geno_object.__new__(type(value))
        for field in _dataclasses_fields(value):
            _object_setattr(
                copied_constructor, field.name, _object_getattribute(value, field.name)
            )
        return copied_constructor
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return dict(value)
    # A tuple comes back as is: it cannot be written in place, so a write
    # through it rebuilds it around its one element on the path
    # (``_geno_own_step``).
    return value


def _geno_own_step(trail: Any, is_index: Any, key: Any) -> Any:
    """Own the next part of a field write's path that goes through a tuple.

    *trail* holds ``[value, is_index, key]`` for each part reached so far,
    the root first; the part *key* names is owned and appended. Each step
    runs before the next index is evaluated, as the interpreter's path
    does. A tuple cannot be written in place, so only the element the write
    goes through is copied, and the tuple is rebuilt around it and put back
    where it was (#129). Returns the root, rebuilt when it is a tuple.
    """
    parent = trail[-1][0]
    if type(parent) is tuple:
        element = _safe_index(parent, key)
        child = _geno_unshared_part(element)
        trail += [[child, is_index, key]]
        if child is not element:
            _geno_put_back(trail)
    elif is_index:
        trail += [[_geno_own_index(parent, key), is_index, key]]
    else:
        trail += [[_geno_own_field(parent, key), is_index, key]]
    return trail[0][0]


def _geno_put_back(trail: Any) -> None:
    """Put the last part of *trail* back, rebuilding each tuple above it."""
    index = len(trail) - 1
    while index > 0:
        value, is_index, key = trail[index]
        parent = trail[index - 1][0]
        if type(parent) is not tuple:
            if is_index:
                parent[key] = value
            else:
                _object_setattr(parent, key, value)
            return
        position = key + len(parent) if key < 0 else key
        trail[index - 1][0] = parent[:position] + (value,) + parent[position + 1 :]
        index -= 1


def _geno_own_field(parent: Any, field_name: str) -> Any:
    """Read a field on the way to a field write, unsharing it first.

    A snapshot keeps one copy of a part that two places shared, so the part
    is copied and put back before the write reaches it; the write then never
    shows through another path to the same part (#129).
    """
    child = get_field(parent, field_name)
    if not isinstance(parent, Constructor):
        return child
    unshared = _geno_unshared_part(child)
    if unshared is not child:
        _object_setattr(parent, field_name, unshared)
    return unshared


def _geno_own_index(container: Any, index: Any) -> Any:
    """Index on the way to a field write, unsharing the element first (#129)."""
    child = _safe_index(container, index)
    if not isinstance(container, (list, dict, _GenoArray)):
        return child
    unshared = _geno_unshared_part(child)
    if unshared is not child:
        container[index] = unshared
    return unshared


# =============================================================================
# Built-in Types
# =============================================================================


@dataclass(frozen=True, repr=False)
class Some(Constructor, Generic[T]):
    __slots__ = ("value",)
    value: T


@dataclass(frozen=True, repr=False)
class _None(Constructor):
    __slots__ = ()
    pass


# Use None_ to avoid conflict with Python None
None_ = _None()


@dataclass(frozen=True, repr=False)
class Ok(Constructor, Generic[T]):
    __slots__ = ("value",)
    value: T


@dataclass(frozen=True, repr=False)
class Err(Constructor, Generic[E]):
    __slots__ = ("error",)
    error: E


@dataclass(frozen=True, repr=False)
class HttpRequest(Constructor):
    __slots__ = ("body", "headers", "method", "path", "query")
    method: str
    path: str
    query: str
    headers: list
    body: str


@dataclass(frozen=True, repr=False)
class HttpResponse(Constructor):
    __slots__ = ("body", "headers", "status")
    status: int
    body: str
    headers: list


@dataclass(frozen=True, repr=False)
class ProcessResult(Constructor):
    __slots__ = ("exit_code", "stderr", "stdout")
    exit_code: int
    stdout: str
    stderr: str


@dataclass(frozen=True, repr=False)
class FileKindFile(Constructor):
    __slots__ = ()


@dataclass(frozen=True, repr=False)
class FileKindDirectory(Constructor):
    __slots__ = ()


@dataclass(frozen=True, repr=False)
class FileKindSymlink(Constructor):
    __slots__ = ()


@dataclass(frozen=True, repr=False)
class FileKindOther(Constructor):
    __slots__ = ()


@dataclass(frozen=True, repr=False)
class FileMetadata(Constructor):
    __slots__ = ("kind", "modified_ms", "size")
    kind: Constructor
    size: int
    modified_ms: int


class _PropagateReturn(Exception):
    """Internal: raised by _propagate() to trigger early return from ?."""

    def __init__(self, value: Any) -> None:
        self.value = value


class _GenoContractViolation(RuntimeError):
    """Internal: uncatchable requires/ensures failure.

    Built by ``_geno_contract_violation``; carries the structured fields of
    the interpreter's ``ContractViolationError`` (proposal 0018).
    ``call_depth`` is ``None`` on compiled backends.
    """

    clause: Any = None
    reason: Any = None
    clause_index: Any = None
    function: Any = None
    clause_text: Any = None
    arguments: Any = None
    result_display: Any = None
    checked_values: Any = ()
    call_depth: Any = None


def _geno_named_constructor(cls: Any, name: str) -> Any:
    """Give a constructor class renamed away from a host name its Geno name.

    The compiler renames a constructor such as ``T`` to ``T_g`` (see
    geno/host_names.py); values still print and match as ``T``.
    """
    cls.__name__ = name
    cls.__qualname__ = name
    return cls


def _geno_panic(message: str) -> None:
    """End the program with *message*: Geno code cannot recover from a panic."""
    raise _geno_panic_error(message)


def _geno_panic_error(message: str) -> Any:
    """The exception a panic raises: a ``RuntimeError`` marked as a panic.

    Provenance for classifiers (``geno.panic_outcome``): the compiled
    runtime's resource limits are plain ``RuntimeError``s recognized by their
    fixed messages, so a panic whose own text reads like one ("List size
    exceeds limit") carries ``_geno_panic`` to stay a panic. Only ``panic``,
    ``option_expect``, ``result_expect`` and compiler-emitted panics set it.
    """
    error: Any = RuntimeError(message)
    error._geno_panic = True
    return error


def _propagate(val: Any) -> Any:
    """Runtime support for the ? operator."""
    if isinstance(val, Some):
        return val.value
    if isinstance(val, _None):
        raise _PropagateReturn(val)
    if isinstance(val, Ok):
        return val.value
    if isinstance(val, Err):
        raise _PropagateReturn(val)
    raise RuntimeError(
        f"? operator requires Option or Result, got {type(val).__name__}"
    )


# =============================================================================
# Runtime Functions
# =============================================================================


def length(lst: list) -> int:
    return _require_safe_js_int(len(lst), "length result")


def head(lst: list[Any]) -> Any:
    if not lst:
        raise RuntimeError("head of empty list")
    return lst[0]


def tail(lst: list) -> list:
    if not lst:
        raise RuntimeError("tail of empty list")
    return lst[1:]


def append(lst: list[Any], item: Any) -> list[Any]:
    new_len = len(lst) + 1
    if new_len > _MAX_COLLECTION_SIZE:
        raise RuntimeError(
            f"List size exceeds limit ({new_len} > {_MAX_COLLECTION_SIZE})"
        )
    result = [*lst, item]
    return result


def concat(lst1: list, lst2: list) -> list:
    new_len = len(lst1) + len(lst2)
    if new_len > _MAX_COLLECTION_SIZE:
        raise RuntimeError(
            f"List size exceeds limit ({new_len} > {_MAX_COLLECTION_SIZE})"
        )
    return lst1 + lst2


def set_at(lst: list[Any], index: int, value: Any) -> list[Any]:
    if not isinstance(index, int):
        raise RuntimeError("set_at index must be integer")
    if index < 0 or index >= len(lst):
        raise RuntimeError("set_at index out of range")
    updated = list(lst)
    updated[index] = value
    return updated


def slice_(lst: list, start: int, stop: int) -> list:
    start = max(0, start)
    stop = min(len(lst), stop)
    return lst[start:stop]


def filter_(lst: list, pred: Callable) -> list:
    return [x for x in lst if pred(x)]


def map_(lst: list, func: Callable) -> list:
    result = []
    for x in lst:
        y = func(x)
        # Per-element check keeps the int-bit ceiling enforced even if a
        # closure's _safe_* wrappers were ever optimized out.
        _check_value_size(y)
        result.append(y)
    return result


def fold(lst: list[Any], init: Any, func: Callable[..., Any]) -> Any:
    acc = init
    for x in lst:
        acc = func(acc, x)
        _check_value_size(acc)
    return acc


def _geno_holds_nan(value: Any) -> bool:
    """Whether *value* is or contains a nan, so that it equals nothing.

    Python's ``==`` and ``in`` take two references to one object in a
    collection as equal without comparing them. That is only wrong for nan, so
    a positive answer from them stands unless the value holds one.
    """
    pending: list[Any] = [(value,)]
    seen: dict[int, list[tuple[Any, Any]]] = {}
    while pending:
        for item in pending.pop():
            kind = type(item)
            if kind is float:
                if item != item:
                    return True
                continue
            if kind in (int, str, bool, _GenoBytes) or item is None:
                continue
            if _identity_find(seen, item) is not None:
                continue
            _identity_store(seen, item)
            if isinstance(item, (list, tuple)):
                pending.append(item)
            elif isinstance(item, Constructor):
                pending.append(
                    [
                        _object_getattribute(item, field.name)
                        for field in _dataclasses_fields(item)
                    ]
                )
            elif isinstance(item, (_GenoArray, _GenoVec)):
                pending.append(item._elements)
            elif isinstance(item, _GenoSet):
                pending.append(item._data)
            elif isinstance(item, (dict, _GenoMutableMap)):
                entries = item if isinstance(item, dict) else item._data
                pending += [entries.keys(), entries.values()]
    return False


def _geno_equal(a: Any, b: Any) -> bool:
    """Geno's ``==`` on values that can hold a Float."""
    return bool(a == b) and not _geno_holds_nan(a)


def contains(lst: list[Any], item: Any) -> bool:
    return item in lst and not _geno_holds_nan(item)


def _geno_slice(target: Any, start: Any, stop: Any) -> Any:
    """``target[start:stop]`` on a List, a String, or Bytes.

    A bound is ``None`` when the slice left it out. A negative bound counts
    from the end and one past either end is clamped, so this never fails for
    Int bounds. Strings slice by code point.
    """
    if not isinstance(target, (list, str, _GenoBytes)):
        raise RuntimeError("A slice takes a List, a String, or Bytes")
    for bound in (start, stop):
        if bound is not None and type(bound) is not int:
            raise RuntimeError("A slice bound must be an integer")
    return target[start:stop]


def _geno_format_spec(value: Any, spec: str, kind: Any = None) -> str:
    """``f"{value:spec}"``: format one interpolation under its spec.

    The compiler checked ``spec`` and chose ``kind``: ``"int"``, ``"float"``
    or ``"text"``, for which ``value`` is already the string to pad. Python's
    format mini-language defines what each spec writes; it is applied through
    an f-string because the sandbox worker has no ``format`` builtin. A program that skipped type
    checking passes no kind, and the value's own type picks it.
    """
    if kind is None:
        type_ = spec[-1:]
        if type_ and type_ in "dxXob":
            kind = "int"
        elif type_ and type_ in "fe%":
            kind = "float"
        elif type_ != "s" and type(value) is int:
            kind = "int"
        else:
            kind = "text"
            if not isinstance(value, str):
                value = to_string(value)
    if kind == "int":
        if type(value) is not int:
            raise RuntimeError(f"Format spec '{spec}' needs an Int")
        try:
            return f"{value:{spec}}"
        except ValueError as error:
            if not _geno_is_int_digit_limit_error(error):
                raise
            return _geno_format_long_decimal(value, spec)
    if kind == "float":
        if type(value) not in (int, float):
            raise RuntimeError(f"Format spec '{spec}' needs an Int or a Float")
        try:
            number = float(value)
        except OverflowError:
            # geno/format_spec.py INT_TOO_LARGE_FOR_FLOAT, as int_to_float says it.
            raise RuntimeError("int too large to convert to float") from None
        return f"{number:{spec}}"
    if not isinstance(value, str):
        raise RuntimeError(f"Format spec '{spec}' needs a String here")
    return f"{value:{spec}}"


# geno/format_spec.py _SPEC_RE: [[fill]align][sign][0][width][,][.precision][type]
_GENO_FORMAT_SPEC_RE = _re.compile(
    r"(?:(.)?([<>^]))?([-+ ])?(0)?([1-9][0-9]*)?(,)?(?:\.([0-9]+))?([a-zA-Z%])?",
    _re.DOTALL,
)


def _geno_format_long_decimal(value: int, spec: str) -> str:
    """``f"{value:{spec}}"`` for a decimal type, past CPython's digit limit.

    Copy of geno/format_spec.py ``format_long_decimal``: the digits come
    from ``_geno_int_text`` and the spec is applied as ``format`` applies it.
    Any other spec CPython refused is refused here too.
    """
    match = _GENO_FORMAT_SPEC_RE.fullmatch(spec)
    if match is None or match.group(7) is not None or match.group(8) not in (None, "d"):
        raise RuntimeError(f"Format spec '{spec}' cannot format this Int")
    fill, align, sign, zero, width, comma = match.group(1, 2, 3, 4, 5, 6)
    digits = _geno_int_text(abs(value))
    if comma:
        head = len(digits) % 3 or 3
        digits = digits[:head] + "".join(
            "," + digits[index : index + 3] for index in range(head, len(digits), 3)
        )
    sign = "-" if value < 0 else (sign or "").replace("-", "")
    padding = int(width or 0) - len(sign) - len(digits)
    if padding <= 0:
        return sign + digits
    if zero:
        return sign + "0" * padding + digits
    fill = fill or " "
    if align == "<":
        return sign + digits + fill * padding
    if align == "^":
        left = padding // 2
        return fill * left + sign + digits + fill * (padding - left)
    return fill * padding + sign + digits


def _geno_in(element: Any, container: Any, member: Any = None) -> bool:
    """``element in container``, the operands evaluated in source order.

    ``member`` is the builtin the checker chose; unchecked code dispatches
    on the container.
    """
    if member is None:
        if isinstance(container, str):
            member = string_contains
        elif isinstance(container, list):
            member = contains
        elif isinstance(container, _GenoSet):
            member = set_contains
        elif isinstance(container, _GenoMutableMap):
            member = mutable_map_contains
        else:
            member = map_contains_key
    return bool(member(container, element))


def take_while(lst: list, pred: Callable) -> list:
    result = []
    for x in lst:
        if pred(x):
            result.append(x)
        else:
            break
    return result


def all_(lst: list, pred: Callable) -> bool:
    return all(pred(x) for x in lst)


# How many ``sort`` calls may run inside one another's comparators, as in the
# interpreter: ``sorted`` takes about 6 KiB of C stack that Python's recursion
# limits do not account for, so unbounded nesting would kill the process.
_MAX_NESTED_COMPARATOR_SORTS = 500
_comparator_sorts = [0]


def sort(lst: list, cmp: Callable | None = None) -> list:
    if cmp is None:
        return sorted(lst, key=_geno_sort_key)
    if _comparator_sorts[0] >= _MAX_NESTED_COMPARATOR_SORTS:
        raise RecursionError(
            f"Maximum depth of nested sorts exceeded ({_MAX_NESTED_COMPARATOR_SORTS})."
            " Check for infinite recursion."
        )
    _comparator_sorts[0] += 1
    try:
        return sorted(lst, key=cmp_to_key(cmp))
    finally:
        _comparator_sorts[0] -= 1


def sort_by(lst: list, key_fn: Callable) -> list:
    # Keys first: a callback inside sorted() recurses through its C frame,
    # which is large enough to overflow the stack before Python's limit.
    keys = [_geno_sort_key(key_fn(x)) for x in lst]
    return [lst[i] for i in sorted(range(len(lst)), key=keys.__getitem__)]


def split(s: str, sep: str) -> list:
    _check_collection_kind("List", _split_result_count("split", s, sep))
    result = s.split(sep)
    return result


def join(lst: list, sep: str) -> str:
    return _join_strings_under_limit("join", lst, sep)


def trim(s: str) -> str:
    return s.strip()


def to_lower(s: str) -> str:
    result = s.lower()
    _check_string_result_size("to_lower", len(result))
    return result


def to_upper(s: str) -> str:
    result = s.upper()
    _check_string_result_size("to_upper", len(result))
    return result


def replace(text: str, old: str, new: str) -> str:
    _check_string_result_size("replace", _replace_result_size(text, old, new))
    return text.replace(old, new)


def ends_with(text: str, suffix: str) -> bool:
    return text.endswith(suffix)


def split_once(s: str, sep: str) -> Any:
    if sep == "":
        raise RuntimeError("split_once: delimiter cannot be empty")
    if sep in s:
        parts = s.split(sep, 1)
        _check_collection_kind("Tuple", 2)
        return Some((parts[0], parts[1]))
    return None_


def starts_with(s: str, prefix: str) -> bool:
    return s.startswith(prefix)


def to_chars(s: str) -> list:
    result = list(s)
    _check_collection_size(result)
    return result


def divide(a: Any, b: Any) -> Any:
    if b == 0:
        raise RuntimeError("Division by zero")
    if isinstance(a, int) and isinstance(b, int):
        return _int_trunc_divmod(a, b)[0]
    return a / b


def sqrt(x: float) -> float:
    if x < 0:
        raise RuntimeError("sqrt of negative number")
    return math.sqrt(x)


def floor_(x: float) -> int:
    return _require_safe_js_int(math.floor(x), "floor result")


def ceil_(x: float) -> int:
    return _require_safe_js_int(math.ceil(x), "ceil result")


def round_(x: float) -> int:
    base = math.floor(x)
    rounded = base + (1 if x - base >= 0.5 else 0)
    return _require_safe_js_int(rounded, "round result")


def _widen_mixed(result: Any, *operands: Any) -> Any:
    """An Int result from mixed Int/Float operands is a Float (#137)."""
    if type(result) is int and any(isinstance(each, float) for each in operands):
        return float(result)
    return result


def max_(a: Any, b: Any) -> Any:
    return _widen_mixed(a if a >= b else b, a, b)


def min_(a: Any, b: Any) -> Any:
    return _widen_mixed(a if a <= b else b, a, b)


def sum_(lst: list) -> int:
    total: int = _check_int_bits(sum(lst, 0))
    return total


def float_sum(lst: list) -> float:
    # Not sum(): from Python 3.12 it compensates float rounding, so the result
    # would depend on the host and differ from fold and JavaScript.
    total = 0.0
    for item in lst:
        total += item
    return total


def list_min(lst: list) -> Any:
    return Some(_builtin_min(lst, key=_geno_sort_key)) if lst else None_


def list_max(lst: list) -> Any:
    return Some(_builtin_max(lst, key=_geno_sort_key)) if lst else None_


def is_empty(lst: list) -> bool:
    return not lst


def list_index_of(lst: list, item: Any) -> Any:
    for index, element in enumerate(lst):
        if element == item:
            if _geno_holds_nan(item):
                break
            return Some(index)
    return None_


def count(lst: list, pred: Callable) -> int:
    return sum(1 for item in lst if pred(item))


def unique(lst: list) -> list:
    result: list = []
    seen: set = set()
    for item in lst:
        try:
            if item in seen and not _geno_holds_nan(item):
                continue
            seen.add(item)
        except TypeError:  # an unhashable value (a list): compare instead
            if item in result and not _geno_holds_nan(item):
                continue
        result.append(item)
    return result


def parse_int(s: str) -> Any:
    if not isinstance(s, str):
        raise RuntimeError(f"parse_int expects string, got {type(s).__name__}")
    if len(s) > 1000:
        raise RuntimeError("parse_int: input string too long (max 1000 characters)")
    trimmed = s.strip()
    if _DECIMAL_INT_RE.fullmatch(trimmed) is None:
        return None_
    try:
        value = int(trimmed)
    except ValueError:
        return None_
    if value < _MIN_SAFE_JS_INT or value > _MAX_SAFE_JS_INT:
        return None_
    return Some(_check_collection_size(value))


def _is_valid_float_str(s: str) -> bool:
    """Check if string matches pattern: -?(digits.?digits? | .digits)

    Digits are ASCII `0`-`9` only. `str.isdigit()` is also true for every
    other Unicode decimal digit, which `float()` accepts and JavaScript
    does not.
    """
    i = 0
    n = len(s)
    if n == 0:
        return False
    if s[i] == "-":
        i += 1
    if i >= n:
        return False
    has_digits_before = False
    has_dot = False
    has_digits_after = False
    while i < n and "0" <= s[i] <= "9":
        has_digits_before = True
        i += 1
    if i < n and s[i] == ".":
        has_dot = True
        i += 1
    while i < n and "0" <= s[i] <= "9":
        has_digits_after = True
        i += 1
    if i != n:
        return False
    return has_digits_before or (has_dot and has_digits_after)


def parse_float(s: str) -> Any:
    if not isinstance(s, str):
        raise RuntimeError(f"parse_float expects string, got {type(s).__name__}")
    if len(s) > 1000:
        raise RuntimeError("parse_float: input string too long (max 1000 characters)")
    trimmed = s.strip()
    if not _is_valid_float_str(trimmed):
        return None_
    try:
        value = float(trimmed)
    except ValueError:
        return None_
    if not math.isfinite(value):
        return None_
    return Some(value)


def format_(template: Any, values: Any) -> str:
    if not isinstance(template, str):
        raise RuntimeError(f"format expects string, got {type(template).__name__}")
    if not isinstance(values, list):
        raise RuntimeError(f"format expects list, got {type(values).__name__}")
    parts = template.split("{}")
    if len(parts) - 1 != len(values):
        raise RuntimeError(
            f"format: expected {len(parts) - 1} values, got {len(values)}"
        )
    value_parts = []
    for val in values:
        # Reject huge ints before str-ing them, so a 10-million-digit
        # int doesn't get converted to string just to trip the next
        # collection-size check.
        _check_collection_size(val)
        value_parts.append(_geno_scalar_text(val))
    size = sum(len(part) for part in parts) + sum(len(part) for part in value_parts)
    _check_string_result_size("format", size)
    result = parts[0]
    for i, val in enumerate(value_parts):
        result += val + parts[i + 1]
    return result


def to_string(x: Any) -> str:
    result = _geno_format(x)
    _check_string_result_size("to_string", len(result))
    return result


def add(a: Any, b: Any) -> Any:
    return _check_value_size(a + b)


def subtract(a: Any, b: Any) -> Any:
    return _check_value_size(a - b)


def multiply(a: Any, b: Any) -> Any:
    return _check_value_size(a * b)


def abs_(x: Any) -> Any:
    return abs(x)


def reverse(lst: list) -> list:
    return lst[::-1]


def bit_or(a: int, b: int) -> int:
    return a | b


def range_(*args: int) -> list[int]:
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
    if size > _MAX_COLLECTION_SIZE:
        raise RuntimeError(
            f"List size exceeds limit ({_geno_scalar_text(size)} > {_MAX_COLLECTION_SIZE})"
        )
    return [
        _require_safe_js_int(value, "range result") for value in range(start, end, step)
    ]


def substring(s: str, start: int, stop: int) -> str:
    _require_str("substring", s)
    _require_int("substring", start, "start")
    _require_int("substring", stop, "stop")
    start = max(0, start)
    stop = min(len(s), stop)
    return s[start:stop]


def char_code(s: Any) -> int:
    if not isinstance(s, str):
        raise RuntimeError("char_code expects string")
    if len(s) == 0:
        raise RuntimeError("char_code: empty string")
    return _require_safe_js_int(ord(s[0]), "char_code result")


def from_char_code(n: Any) -> str:
    if not isinstance(n, int):
        raise RuntimeError("from_char_code expects integer")
    if n < 0 or n > 0x10FFFF:
        raise RuntimeError(
            f"from_char_code: code point {_geno_scalar_text(n)} out of range"
        )
    return chr(n)


def float_to_int(x: float) -> int:
    return _require_safe_js_int(int(x), "float_to_int result")


def int_to_float(x: int) -> float:
    return float(x)


def is_some(opt: Any) -> bool:
    return isinstance(opt, Some)


def is_none(opt: Any) -> bool:
    if isinstance(opt, _None):
        return True
    return opt is None


def unwrap(opt: Any) -> Any:
    if isinstance(opt, Some):
        return opt.value
    if isinstance(opt, _None) or opt is None:
        raise RuntimeError("unwrap called on None")
    raise RuntimeError(f"unwrap expects Option, got {type(opt).__name__}")


def panic(message: str) -> None:
    """End the program with *message*; Geno code cannot recover from a panic."""
    raise _geno_panic_error(message)


def unwrap_or(opt: Any, default: Any) -> Any:
    if isinstance(opt, Some):
        return opt.value
    if isinstance(opt, _None) or opt is None:
        return default
    raise RuntimeError(f"unwrap_or expects Option, got {type(opt).__name__}")


def map_insert(m: dict[Any, Any], key: Any, value: Any) -> dict[Any, Any]:
    if key not in m:
        _check_collection_kind("Map", len(m) + 1)
    new_map = dict(m)
    new_map[key] = value
    return new_map


def map_is_empty(m: dict[Any, Any]) -> bool:
    return not m


def map_get_or(m: dict[Any, Any], key: Any, default: Any) -> Any:
    return m.get(key, default)


def map_size(m: dict[Any, Any]) -> int:
    return len(m)


def map_contains_key(m: dict[Any, Any], key: Any) -> bool:
    return key in m


def map_remove(m: dict[Any, Any], key: Any) -> dict[Any, Any]:
    return {k: v for k, v in m.items() if k != key}


def map_keys(m: dict[Any, Any]) -> list[Any]:
    _check_collection_kind("List", len(m))
    return list(m.keys())


def map_values(m: dict[Any, Any]) -> list[Any]:
    _check_collection_kind("List", len(m))
    return list(m.values())


def map_get(m: dict[Any, Any], key: Any) -> Any:
    if key in m:
        return Some(m[key])
    return None_


# A standalone program's stdout: its `__main__` guard sets this. Elsewhere the
# host owns stdout, and decides when it is flushed and what a failed write means.
_geno_stdout: Any = None


def _geno_write_output(text: str, flush: bool = False) -> None:
    """Print a line of the program's output."""
    try:
        print(text, flush=flush)
    except OSError as exc:
        if _geno_stdout is None:
            raise
        _geno_end_without_stdout(exc)


def _geno_flush_output() -> None:
    """Let a standalone program's output out, before it waits or ends."""
    if _geno_stdout is not None:
        try:
            _geno_stdout.flush()
        except OSError as exc:
            _geno_end_without_stdout(exc)


def _geno_end_without_stdout(exc: Any) -> None:
    """End a standalone program whose stdout takes no more output.

    When its reader went away (`program | head`) there is nothing to say: it
    ends quietly, as `geno run` and other Unix tools do.
    """
    import errno
    import os
    import sys

    # Python's own flush at exit must not fail again.
    os.dup2(os.open(os.devnull, os.O_WRONLY), _geno_stdout.fileno())
    if exc.errno != errno.EPIPE:
        reason = exc.strerror or exc
        print(f"Error: cannot write output: {reason}", file=sys.stderr)
    sys.exit(1)


def print_(value: Any) -> None:
    _require_cap("print", "print")
    text = _geno_format(value)
    _require_utf8_text("print", text)
    _geno_write_output(text)
    return None


def _int_trunc_divmod(a: int, b: int) -> tuple[int, int]:
    """Integer division/modulo with truncation-toward-zero semantics."""
    if b == 0:
        raise RuntimeError("Division by zero")
    quotient = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        quotient = -quotient
    remainder = a - (b * quotient)
    return quotient, remainder


def _numeric_mod(a: Any, b: Any) -> Any:
    """Numeric remainder paired with truncation-toward-zero division."""
    if b == 0:
        raise RuntimeError("Division by zero")
    if isinstance(a, int) and isinstance(b, int):
        return _int_trunc_divmod(a, b)[1]
    if math.isnan(a) or math.isnan(b) or math.isinf(a):
        return float("nan")
    return math.fmod(a, b)


def _safe_div(a: Any, b: Any) -> Any:
    """Division that uses integer division for int/int, true division otherwise."""
    if b == 0:
        raise RuntimeError("Division by zero")
    if isinstance(a, int) and isinstance(b, int):
        return _int_trunc_divmod(a, b)[0]
    return a / b


def _int_div(a: int, b: int) -> int:
    """Fast truncation-toward-zero division (types known at compile time)."""
    if b == 0:
        raise RuntimeError("Division by zero")
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q


def _int_mod(a: int, b: int) -> int:
    """Fast remainder paired with truncation-toward-zero division
    (types known at compile time)."""
    if b == 0:
        raise RuntimeError("Division by zero")
    r = a % b
    if r != 0 and (a < 0) != (b < 0):
        r -= b
    return r


def _float_div(a: float, b: float) -> float:
    """Fast float division (types known at compile time)."""
    if b == 0:
        raise RuntimeError("Division by zero")
    return a / b


def _safe_sub(a: Any, b: Any) -> Any:
    """Subtraction with integer overflow guard."""
    result = a - b
    if isinstance(result, int) and result.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({result.bit_length()} bits)")
    return result


def _div_zero() -> None:
    """Cold path: raise Geno's standard division-by-zero error."""
    raise RuntimeError("Division by zero")


def _int_oob(value: int) -> int:
    """Cold path: raise Geno's standard integer-size error.

    Backs the inline integer-bits guards the compiler emits for statically
    Int arithmetic; message must match _check_int_bits / _safe_add.
    """
    raise RuntimeError(f"Integer exceeds maximum size ({value.bit_length()} bits)")


def _list_size_exceeded(size: int) -> None:
    """Cold path: raise Geno's standard list-size error."""
    raise RuntimeError(
        f"List size exceeds limit ({_geno_scalar_text(size)} > {_MAX_COLLECTION_SIZE})"
    )


def _safe_mod(a: Any, b: Any) -> Any:
    """Modulo with division-by-zero guard."""
    return _numeric_mod(a, b)


def _check_int_bits(result: Any) -> Any:
    """Enforce integer bit-length limits."""
    if isinstance(result, int) and result.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({result.bit_length()} bits)")
    return result


def _check_pow_result(result: Any) -> Any:
    """Enforce Geno's real-number exponentiation contract."""
    if type(result).__name__ == "complex":
        raise RuntimeError("Exponentiation result is not a real number")
    return _check_int_bits(result)


def _safe_pow(a, b):
    """Exponentiation with pre-check and integer overflow guard."""
    if isinstance(a, int) and isinstance(b, int) and a not in (-1, 0, 1) and b > 0:
        # The least the result can take, and at least half of what it does;
        # _check_pow_result checks the exact size.
        est_bits = (a.bit_length() - 1) * b + 1
        if est_bits > _MAX_INTEGER_BITS:
            raise RuntimeError(
                "Exponentiation result too large (estimated "
                f"{_geno_scalar_text(est_bits)} bits)"
            )
    try:
        result = a**b
    except Exception as exc:
        if type(exc).__name__ == "OverflowError":
            raise RuntimeError("Exponentiation result too large") from exc
        if type(exc).__name__ == "ZeroDivisionError":
            raise RuntimeError("Division by zero") from exc
        raise
    return _check_pow_result(result)


def _safe_bitand(a, b):
    """Bitwise-and with integer overflow guard."""
    return _check_int_bits(a & b)


def _safe_bitor(a, b):
    """Bitwise-or with integer overflow guard."""
    return _check_int_bits(a | b)


def _safe_bitxor(a, b):
    """Bitwise-xor with integer overflow guard."""
    return _check_int_bits(a ^ b)


def _safe_lshift(a, b):
    """Left-shift with shift-size pre-check and integer overflow guard."""
    if isinstance(b, int) and b < 0:
        raise RuntimeError("Negative shift count")
    if isinstance(b, int) and b > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Left shift amount too large ({_geno_scalar_text(b)} bits)")
    return _check_int_bits(a << b)


def _safe_rshift(a, b):
    """Right-shift with shift-size pre-check and integer overflow guard."""
    if isinstance(b, int) and b < 0:
        raise RuntimeError("Negative shift count")
    if isinstance(b, int) and b > _MAX_INTEGER_BITS:
        raise RuntimeError(
            f"Right shift amount too large ({_geno_scalar_text(b)} bits)"
        )
    return _check_int_bits(a >> b)


def _safe_invert(a):
    """Bitwise inversion with integer overflow guard."""
    return _check_int_bits(~a)


# =============================================================================
# Pattern Matching Helper
# =============================================================================


def match_constructor(value, constructor_name: str):
    """Check if value matches a constructor name."""
    if isinstance(value, Constructor):
        return type(value).__name__ == constructor_name or (
            constructor_name == "None" and isinstance(value, _None)
        )
    return False


_BLOCKED_FIELD_NAMES = frozenset(
    {
        "__class__",
        "__bases__",
        "__mro__",
        "__subclasses__",
        "__globals__",
        "__code__",
        "__builtins__",
        "__dict__",
        "__self__",
        "__func__",
        "__closure__",
        "__annotations__",
        "__kwdefaults__",
        "__defaults__",
        "__module__",
        "__qualname__",
        "__wrapped__",
        "__init_subclass__",
        "__set_name__",
        "__getattribute__",
        "__subclasshook__",
        # str.format() / str.format_map() perform C-level attribute traversal.
        "format",
        "format_map",
        "gi_frame",
        "gi_code",
        "cr_frame",
        "cr_code",
        "ag_frame",
        "ag_code",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_code",
        # Traceback/exception chain attributes
        "__traceback__",
        "__cause__",
        "__context__",
        "__suppress_context__",
        "tb_frame",
        "tb_next",
        "tb_lineno",
    }
)


def get_field(value, field_name: str):
    """Get a field from a constructor value.

    Security: Rejects private attributes and blocked attribute names
    to prevent sandbox escape via attribute access.
    """
    import dataclasses as _dc

    if field_name in _BLOCKED_FIELD_NAMES or field_name.startswith("_"):
        # A Geno record may declare `_x` or `format`, and a module may export
        # one; nothing else by such a name is reachable as a field.
        if isinstance(value, _SimpleNamespace) and field_name in value.__dict__:
            return value.__dict__[field_name]
        try:
            declared = isinstance(value, Constructor) and any(
                field.name == field_name for field in _dataclasses_fields(value)
            )
        except TypeError:
            declared = False
        if declared:
            return _object_getattribute(value, field_name)
        raise RuntimeError(
            f"Access to field '{field_name}' is not allowed (private attribute)"
        )

    try:
        value_dict = _object_getattribute(value, "__dict__")
    except AttributeError:
        value_dict = None
    if isinstance(value_dict, dict) and field_name in value_dict:
        return value_dict[field_name]

    try:
        dataclass_fields = _dc.fields(value)
    except TypeError:
        dataclass_fields = ()
    for field in dataclass_fields:
        if field.name == field_name:
            return _object_getattribute(value, field_name)

    for cls in type(value).__mro__:
        if field_name not in cls.__dict__:
            continue
        attr = cls.__dict__[field_name]
        if type(attr).__name__ in {"member_descriptor", "getset_descriptor"}:
            return _object_getattribute(value, field_name)
        type_name = type(value).__name__
        raise RuntimeError(f"'{type_name}' has no field '{field_name}'")

    type_name = type(value).__name__
    raise RuntimeError(f"'{type_name}' has no field '{field_name}'")


# Default collection size limit; can be overridden by injecting
# _GENO_MAX_COLLECTION_SIZE into globals before exec (compile_and_exec)
# or via the GENO_MAX_COLLECTION_SIZE env var (ProcessSandbox worker).
try:
    _MAX_COLLECTION_SIZE = _GENO_MAX_COLLECTION_SIZE  # type: ignore[name-defined]
except NameError:
    _MAX_COLLECTION_SIZE = 10_000_000


# Default integer bit-length ceiling (~10,000 decimal digits); can be
# overridden by injecting _GENO_MAX_INTEGER_BITS into globals before exec
# or via the GENO_MAX_INTEGER_BITS env var forwarded by ProcessSandbox.
try:
    _MAX_INTEGER_BITS = _GENO_MAX_INTEGER_BITS  # type: ignore[name-defined]
except NameError:
    _MAX_INTEGER_BITS = 33_219


def _check_collection_size(result):
    """Raise if a reachable value exceeds configured runtime size limits.

    This backs generated-code expression checks as well as helper return
    checks. Walk nested compiled-runtime containers so a small outer list or
    constructor cannot hide an over-limit inner value.
    """
    stack: list[Any] = [result]
    visited: dict[int, list[tuple[Any, Any]]] = {}
    while stack:
        value = stack.pop()
        if isinstance(value, bool):
            # bool is an int subclass; don't apply the bit-length check to it.
            continue
        if isinstance(value, int):
            if value.bit_length() > _MAX_INTEGER_BITS:
                raise RuntimeError(
                    f"Integer exceeds maximum size ({value.bit_length()} bits)"
                )
            continue
        if isinstance(value, str):
            _check_collection_kind("String", len(value))
            continue
        if isinstance(value, _GenoBytes):
            _check_collection_kind("Bytes", len(value))
            continue

        if _identity_find(visited, value) is not None:
            continue

        if isinstance(value, list):
            _identity_store(visited, value)
            _check_collection_kind("List", len(value))
            stack.extend(value)
            continue
        if isinstance(value, tuple):
            _identity_store(visited, value)
            _check_collection_kind("Tuple", len(value))
            stack.extend(value)
            continue
        if isinstance(value, dict):
            _identity_store(visited, value)
            _check_collection_kind("Map", len(value))
            stack.extend(value.keys())
            stack.extend(value.values())
            continue

        if isinstance(value, _GenoArray):
            _identity_store(visited, value)
            _check_collection_kind("Array", len(value))
            stack.extend(value._elements)
            continue

        if isinstance(value, _GenoVec):
            _identity_store(visited, value)
            _check_collection_kind("Vec", len(value))
            stack.extend(value._elements)
            continue

        if isinstance(value, _GenoSet):
            _identity_store(visited, value)
            _check_collection_kind("Set", len(value))
            stack.extend(value._data)
            continue

        if isinstance(value, _GenoMutableMap):
            _identity_store(visited, value)
            _check_collection_kind("MutableMap", len(value._data))
            stack.extend(value._data.keys())
            stack.extend(value._data.values())
            continue

        if isinstance(value, Constructor):
            _identity_store(visited, value)
            stack.extend(
                _object_getattribute(value, field.name)
                for field in _dataclasses_fields(value)
            )
    return result


_SIZED_KINDS: dict[Any, str] = {
    str: "String",
    _GenoBytes: "Bytes",
    list: "List",
    tuple: "Tuple",
    dict: "Map",
}


def _check_value_size(value: Any) -> Any:
    """Check *value* itself against the size limits, not what it holds.

    What it holds was checked as it was made, and a reference collection as it
    grew. What a host hands in was not: see ``_check_collection_size``.
    """
    kind = _SIZED_KINDS.get(type(value))
    if kind is not None:
        _check_collection_kind(kind, len(value))
    elif type(value) is int and value.bit_length() > _MAX_INTEGER_BITS:
        _int_oob(value)
    return value


def _check_collection_kind(kind: str, size: int) -> None:
    if size > _MAX_COLLECTION_SIZE:
        raise RuntimeError(
            f"{kind} size exceeds limit ({_geno_scalar_text(size)} > {_MAX_COLLECTION_SIZE})"
        )


def _checked_pairs(pairs: list) -> list:
    """Return *pairs*, unless the limit is below the two values of a pair."""
    if pairs:
        _check_collection_kind("Tuple", 2)
    return pairs


class _GenoText:
    """Collects the text of values, piece by piece."""

    # How much of a long Bytes value to write before the limit is sure to
    # be met; None writes all of it.
    budget: Any = None

    def __init__(self) -> None:
        self.parts: list[str] = []

    # Takes the next piece. A writer with a limit has a method for it.
    append: Callable[[str], None]

    def append_value(self, value: Any, *, top_level: bool = True) -> None:
        """Write *value*; a String at the top level is not quoted."""
        if not self._append_leaf(value, top_level):
            _geno_unwind(self._append_container(value, {}))

    def _append_quoted_string(self, value: str) -> None:
        self.append(_geno_quote_string(value))

    def _append_leaf(self, value: Any, top_level: bool = False) -> bool:
        """Write a value that holds no other; False for a container."""
        if isinstance(value, _GENO_CONTAINERS):
            if not isinstance(value, Constructor) or value.__dataclass_fields__:
                return False
            self.append("None" if isinstance(value, _None) else type(value).__name__)
        elif value is None:
            self.append("()")
        elif isinstance(value, bool):
            self.append("true" if value else "false")
        elif isinstance(value, str):
            if top_level:
                self.append(value)
            else:
                self._append_quoted_string(value)
        elif isinstance(value, _GenoBytes):
            self.append("Bytes(")
            head = value if self.budget is None else value[: (self.budget // 2) + 2]
            self.append(head.hex())
            self.append(")" if len(head) == len(value) else "0")
        elif callable(value):
            self.append("<function>")
        else:
            self.append(_geno_scalar_text(value))
        return True

    def _append_container(self, value: Any, active: Any) -> Any:
        """Write a container, as a walk for ``_geno_unwind``."""
        if isinstance(value, Constructor):
            self.append("None" if isinstance(value, _None) else type(value).__name__)
            separator = "("
            for name in value.__dataclass_fields__:
                self.append(separator)
                separator = ", "
                self.append(name)
                self.append(": ")
                item = _object_getattribute(value, name)
                if not self._append_leaf(item):
                    yield self._append_container(item, active)
            self.append(")")
            return

        entries: Any = None
        items: Any = value
        if isinstance(value, list):
            opening, closing = "[", "]"
        elif isinstance(value, tuple):
            opening, closing = "(", ")"
        elif isinstance(value, dict):
            opening, closing, entries = "{", "}", value
        elif isinstance(value, _GenoMutableMap):
            opening, closing, entries = "MutableMap({", "})", value._data
        elif isinstance(value, _GenoSet):
            opening, closing, items = "Set({", "})", None
        else:
            opening = "Array([" if isinstance(value, _GenoArray) else "Vec(["
            closing, items = "])", value._elements
        if not _geno_enter(active, value):
            self.append(opening + "..." + closing)
            return

        self.append(opening)
        first = True
        if entries is not None:
            for key, item in entries.items():
                if not first:
                    self.append(", ")
                first = False
                if not self._append_leaf(key):
                    yield self._append_container(key, active)
                self.append(": ")
                if not self._append_leaf(item):
                    yield self._append_container(item, active)
        else:
            if items is None:
                items = sorted(value._data, key=_geno_sort_key)
            for item in items:
                if not first:
                    self.append(", ")
                first = False
                if not self._append_leaf(item):
                    yield self._append_container(item, active)
        if isinstance(value, tuple) and len(value) == 1:
            self.append(",")
        self.append(closing)
        _geno_leave(active, value)

    def finish(self) -> str:
        return "".join(self.parts)


class _GenoFString(_GenoText):
    """Accumulate interpolation parts only while their combined size fits."""

    def __init__(self) -> None:
        super().__init__()
        self.size = 0
        self.budget = _MAX_COLLECTION_SIZE

    def append(self, part: str) -> None:
        size = self.size + len(part)
        _check_collection_kind("String", size)
        self.size = size
        if part:
            self.parts.append(part)

    def _append_quoted_string(self, value: str) -> None:
        # An escape is at most 6 characters.
        if self.size + 6 * len(value) + 2 <= self.budget:
            self.append(_geno_quote_string(value))
            return
        self.append('"')
        for char in value:
            self.append(_geno_quote_string(char)[1:-1])
        self.append('"')

    async def finish_async(self) -> str:
        return self.finish()


async def _awaited(value: Any) -> Any:
    """*value*, for compiled code that needs an ``await`` around it."""
    return value


# =============================================================================
# Contract Failures
# =============================================================================

# The longest rendering of one value in a contract failure, in code points
# (geno/runtime_report.py ARGUMENT_DISPLAY_LIMIT; a test pins the copies).
_GENO_ARGUMENT_DISPLAY_LIMIT = 64


class _GenoDisplayLimitReached(Exception):
    """Internal: the bounded renderer has more than its limit."""


class _GenoBoundedDisplay(_GenoFString):
    """The f-string writer with a display budget instead of the size limit.

    It stops (raises ``_GenoDisplayLimitReached``) once more than *limit*
    code points are written.
    """

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = self.budget = limit

    def append(self, part: str) -> None:
        self.size += len(part)
        if part:
            self.parts += [part]
        if self.size > self.limit:
            raise _GenoDisplayLimitReached


def _geno_format_bounded(value: Any, limit: int) -> str:
    """The diagnostic rendering of *value*, truncated to *limit* code points.

    Strings are quoted at every depth. Equal to rendering the whole value and
    keeping its first ``limit - 3`` code points plus ``...`` when longer, but
    the walk stops once more than *limit* code points are written. Function
    values render as ``<function>`` (proposal 0018, section 6), as on the
    interpreter and in JavaScript.
    """
    writer = _GenoBoundedDisplay(limit)
    try:
        writer.append_value(value, top_level=False)
    except _GenoDisplayLimitReached:
        pass
    text = writer.finish()
    if writer.size <= limit:
        return text
    return text[: max(limit - 3, 0)] + "..."


def _geno_contract_message(
    clause: str,
    reason: str,
    function: str,
    clause_text: Any,
    clause_index: int,
    arguments: Any,
    result: Any,
    checked_values: Any,
) -> str:
    """Copy of geno/runtime_report.py ``contract_message`` (a test pins it)."""
    label = "Precondition failed" if clause == "requires" else "Postcondition failed"
    shown_arguments = ", ".join(name + ": " + value for name, value in arguments)
    shown_clause = clause_text if clause_text else "clause #" + str(clause_index + 1)
    message = label + ": " + function + "(" + shown_arguments + ") "
    message += clause + " " + shown_clause
    notes = []
    if reason == "propagate":
        notes.append("'?' propagated None/Err")
    if result is not None:
        notes.append("result was " + result)
    if checked_values:
        rebound = ", ".join(name + " was " + value for name, value in checked_values)
        notes.append(rebound + " when checked")
    if notes:
        message += " (" + "; ".join(notes) + ")"
    return message


def _geno_assertion_error(text: Any, limit: int, *operands: Any) -> Any:
    """The exception a failed ``assert`` raises (the caller raises it).

    Words it as geno/runtime_report.py ``assertion_message`` (a test pins it).
    """
    message = "Assertion failed: " + text if text else "Assertion failed"
    if operands:
        left, right = (_geno_format_bounded(value, limit) for value in operands)
        message += " (left was " + left + ", right was " + right + ")"
    return RuntimeError(message)


def _geno_contract_violation(
    clause: str,
    reason: str,
    clause_index: int,
    function: str,
    clause_text: Any,
    names: Any,
    values: Any,
    result: Any = _GENO_MISSING,
    checked: Any = None,
) -> Any:
    """The exception a failed contract clause raises (the caller raises it).

    *values* are the call's arguments; *checked*, when given, are the
    parameters' values at an ``ensures`` check in a function whose body
    rebound a parameter, and those that differ are reported too. *result*
    is the returned value, for ``ensures``.
    """
    limit = _GENO_ARGUMENT_DISPLAY_LIMIT
    arguments = tuple(
        (name, _geno_format_bounded(value, limit)) for name, value in zip(names, values)
    )
    checked_values: Any = ()
    if checked is not None:
        shown = tuple(
            (name, _geno_format_bounded(value, limit))
            for name, value in zip(names, checked)
        )
        checked_values = tuple(
            pair for pair, argument in zip(shown, arguments) if pair != argument
        )
    result_display = (
        None if result is _GENO_MISSING else _geno_format_bounded(result, limit)
    )
    error: Any = _GenoContractViolation(
        _geno_contract_message(
            clause,
            reason,
            function,
            clause_text,
            clause_index,
            arguments,
            result_display,
            checked_values,
        )
    )
    error.clause = clause
    error.reason = reason
    error.clause_index = clause_index
    error.function = function
    error.clause_text = clause_text
    error.arguments = arguments
    error.result_display = result_display
    error.checked_values = checked_values
    return error


def _check_string_result_size(func_name: str, size: int) -> None:
    try:
        _check_collection_kind("String", size)
    except RuntimeError as exc:
        raise RuntimeError(f"{func_name}: {exc}") from exc


def _split_result_count(func_name: str, text: str, delimiter: str) -> int:
    if delimiter == "":
        raise RuntimeError(f"{func_name}: delimiter cannot be empty")
    return text.count(delimiter) + 1


def _join_strings_under_limit(func_name: str, parts: list, separator: str) -> str:
    string_parts = [str(part) for part in parts]
    size = sum(len(part) for part in string_parts)
    if len(string_parts) > 1:
        size += len(separator) * (len(string_parts) - 1)
    _check_string_result_size(func_name, size)
    return separator.join(string_parts)


def _replace_result_size(text: str, old: str, new: str) -> int:
    if old == "":
        return len(text) + (len(text) + 1) * len(new)
    return len(text) + text.count(old) * (len(new) - len(old))


def _safe_add(a, b):
    """Addition that enforces collection size limits on str/bytes/list results."""
    # Pre-check size before allocation to prevent OOM on huge operands
    if isinstance(a, (str, _GenoBytes, list)) and isinstance(b, type(a)):
        expected = len(a) + len(b)
        if expected > _MAX_COLLECTION_SIZE:
            kind = (
                "String"
                if isinstance(a, str)
                else ("Bytes" if isinstance(a, _GenoBytes) else "List")
            )
            raise RuntimeError(
                f"{kind} size exceeds limit ({expected} > {_MAX_COLLECTION_SIZE})"
            )
    result = a + b
    if isinstance(result, int) and result.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({result.bit_length()} bits)")
    return result


def _safe_mul(a, b):
    """Multiplication that enforces collection size limits on str/list results."""
    # Pre-check size before allocation to prevent OOM on huge multipliers
    if isinstance(a, (str, list)) and isinstance(b, int):
        expected = len(a) * max(b, 0)
        if expected > _MAX_COLLECTION_SIZE:
            kind = "String" if isinstance(a, str) else "List"
            raise RuntimeError(
                f"{kind} size exceeds limit ({expected} > {_MAX_COLLECTION_SIZE})"
            )
    elif isinstance(b, (str, list)) and isinstance(a, int):
        expected = len(b) * max(a, 0)
        if expected > _MAX_COLLECTION_SIZE:
            kind = "String" if isinstance(b, str) else "List"
            raise RuntimeError(
                f"{kind} size exceeds limit ({expected} > {_MAX_COLLECTION_SIZE})"
            )
    result = a * b
    if isinstance(result, int) and result.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({result.bit_length()} bits)")
    return result


class _GenoArray:
    """Mutable fixed-size array (reference type)."""

    __slots__ = ("_elements",)

    def __init__(self, elements):
        self._elements = elements

    def __len__(self):
        return len(self._elements)

    def __getitem__(self, index):
        return self._elements[index]

    def __setitem__(self, index, value):
        self._elements[index] = value

    def __eq__(self, other):
        if not isinstance(other, _GenoArray):
            return False
        return self._elements == other._elements

    def __iter__(self):
        # Snapshot to match interpreter semantics: mutations during iteration
        # must not affect the current loop.
        return iter(list(self._elements))

    def __repr__(self):
        return f"Array({self._elements!r})"


def array_new(size, default):
    if not isinstance(size, int):
        raise RuntimeError("array_new size must be an integer")
    if size < 0:
        raise RuntimeError(
            f"array_new size must be non-negative, got {_geno_scalar_text(size)}"
        )
    if size > _MAX_COLLECTION_SIZE:
        raise RuntimeError(
            f"Array size exceeds limit ({_geno_scalar_text(size)} > {_MAX_COLLECTION_SIZE})"
        )
    if isinstance(default, _IMMUTABLE_COPY_TYPES):
        return _GenoArray([default] * size)
    return _GenoArray([_geno_deepcopy(default) for _ in range(size)])


def array_from_list(lst):
    if not isinstance(lst, list):
        raise RuntimeError(f"array_from_list expects list, got {type(lst).__name__}")
    if len(lst) > _MAX_COLLECTION_SIZE:
        raise RuntimeError(
            f"Array size exceeds limit ({len(lst)} > {_MAX_COLLECTION_SIZE})"
        )
    imm = _IMMUTABLE_COPY_TYPES
    return _GenoArray(
        [item if isinstance(item, imm) else _geno_deepcopy(item) for item in lst]
    )


def array_get(arr, index):
    if not isinstance(arr, _GenoArray):
        raise RuntimeError(f"array_get expects array, got {type(arr).__name__}")
    if not isinstance(index, int):
        raise RuntimeError("array_get index must be an integer")
    if index < 0 or index >= len(arr):
        raise RuntimeError(
            f"array_get index {_geno_scalar_text(index)} out of bounds (length {len(arr)})"
        )
    return arr[index]


def array_set(arr, index, value):
    if not isinstance(arr, _GenoArray):
        raise RuntimeError(f"array_set expects array, got {type(arr).__name__}")
    if not isinstance(index, int):
        raise RuntimeError("array_set index must be an integer")
    if index < 0 or index >= len(arr):
        raise RuntimeError(
            f"array_set index {_geno_scalar_text(index)} out of bounds (length {len(arr)})"
        )
    arr[index] = (
        value if isinstance(value, _IMMUTABLE_COPY_TYPES) else _geno_deepcopy(value)
    )
    return None


def array_length(arr):
    if not isinstance(arr, _GenoArray):
        raise RuntimeError(f"array_length expects array, got {type(arr).__name__}")
    return _require_safe_js_int(len(arr), "array_length result")


def array_to_list(arr):
    if not isinstance(arr, _GenoArray):
        raise RuntimeError(f"array_to_list expects array, got {type(arr).__name__}")
    return list(arr._elements)


def array_fill(arr, value):
    if not isinstance(arr, _GenoArray):
        raise RuntimeError(f"array_fill expects array, got {type(arr).__name__}")
    elems = arr._elements
    if isinstance(value, _IMMUTABLE_COPY_TYPES):
        elems[:] = [value] * len(elems)
        return None
    for i in range(len(elems)):
        elems[i] = _geno_deepcopy(value)
    return None


def array_copy(arr):
    if not isinstance(arr, _GenoArray):
        raise RuntimeError(f"array_copy expects array, got {type(arr).__name__}")
    imm = _IMMUTABLE_COPY_TYPES
    return _GenoArray(
        [
            item if isinstance(item, imm) else _geno_deepcopy(item)
            for item in arr._elements
        ]
    )


# =============================================================================
# MutableMap
# =============================================================================


class _GenoMutableMap:
    __slots__ = ("_data",)
    _data: dict

    def __init__(self):
        _object_setattr(self, "_data", {})

    def __eq__(self, other):
        if not isinstance(other, _GenoMutableMap):
            return False
        return self._data == other._data


def mutable_map_new():
    return _GenoMutableMap()


def mutable_map_set(m, key, value):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_set expects MutableMap")
    data = m._data
    if key not in data:
        _check_collection_kind("MutableMap", len(data) + 1)
    imm = _IMMUTABLE_COPY_TYPES
    data[key if isinstance(key, imm) else _geno_deepcopy(key)] = (
        value if isinstance(value, imm) else _geno_deepcopy(value)
    )
    return None


def mutable_map_get(m, key):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_get expects MutableMap")
    if key in m._data:
        return Some(m._data[key])
    return None_


def mutable_map_contains(m, key):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_contains expects MutableMap")
    return key in m._data


def mutable_map_delete(m, key):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_delete expects MutableMap")
    m._data.pop(key, None)
    return None


def mutable_map_is_empty(m):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_is_empty expects MutableMap")
    return not m._data


def mutable_map_size(m):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_size expects MutableMap")
    return _require_safe_js_int(len(m._data), "mutable_map_size result")


def mutable_map_keys(m):
    if not isinstance(m, _GenoMutableMap):
        raise RuntimeError("mutable_map_keys expects MutableMap")
    return list(m._data.keys())


# =============================================================================
# Vec (Growable List)
# =============================================================================


class _GenoVec:
    __slots__ = ("_elements",)
    _elements: list

    def __init__(self, elements=None):
        _object_setattr(self, "_elements", elements if elements is not None else [])

    def __len__(self):
        return len(self._elements)

    def __eq__(self, other):
        if not isinstance(other, _GenoVec):
            return False
        return self._elements == other._elements


def vec_new():
    return _GenoVec()


def vec_push(v, item):
    if not isinstance(v, _GenoVec):
        raise RuntimeError("vec_push expects Vec")
    elems = v._elements
    _check_collection_kind("Vec", len(elems) + 1)
    elems.append(
        item if isinstance(item, _IMMUTABLE_COPY_TYPES) else _geno_deepcopy(item)
    )
    return None


def vec_get(v, index):
    if not isinstance(v, _GenoVec):
        raise RuntimeError("vec_get expects Vec")
    if not isinstance(index, int):
        raise RuntimeError("vec_get index must be integer")
    if index < 0 or index >= len(v):
        raise RuntimeError(
            f"vec_get index {_geno_scalar_text(index)} out of bounds (length {len(v)})"
        )
    return v._elements[index]


def vec_set(v, index, value):
    if not isinstance(v, _GenoVec):
        raise RuntimeError("vec_set expects Vec")
    if not isinstance(index, int):
        raise RuntimeError("vec_set index must be integer")
    if index < 0 or index >= len(v):
        raise RuntimeError(
            f"vec_set index {_geno_scalar_text(index)} out of bounds (length {len(v)})"
        )
    v._elements[index] = (
        value if isinstance(value, _IMMUTABLE_COPY_TYPES) else _geno_deepcopy(value)
    )
    return None


def vec_length(v):
    if not isinstance(v, _GenoVec):
        raise RuntimeError("vec_length expects Vec")
    return _require_safe_js_int(len(v), "vec_length result")


def vec_pop(v):
    if not isinstance(v, _GenoVec):
        raise RuntimeError("vec_pop expects Vec")
    if len(v) == 0:
        return None_
    return Some(v._elements.pop())


def vec_to_list(v):
    if not isinstance(v, _GenoVec):
        raise RuntimeError("vec_to_list expects Vec")
    _check_collection_kind("List", len(v))
    return list(v._elements)


def vec_from_list(lst):
    if not isinstance(lst, list):
        raise RuntimeError("vec_from_list expects list")
    _check_collection_kind("Vec", len(lst))
    return _GenoVec(
        [
            item if isinstance(item, _IMMUTABLE_COPY_TYPES) else _geno_deepcopy(item)
            for item in lst
        ]
    )


# =============================================================================
# Set
# =============================================================================


class _GenoAsync:
    """An ``Async[T]`` that runs once, however often it is awaited (#136).

    A Python coroutine can only be awaited once. The first await runs it;
    an await that arrives while that run is in flight waits for it, and a
    later await gets its result, or its error raised again, as a
    JavaScript Promise does. An await that the run itself reaches would wait
    forever, so it is an error.
    """

    __slots__ = ("_awaitable", "_done", "_error", "_result", "_run")

    def __init__(self, awaitable):
        self._awaitable = awaitable
        self._run: Any = None
        self._done = False
        self._result = None
        self._error = None

    def __repr__(self) -> str:
        return "<async>"

    def __await__(self):
        if self._run is None:
            self._run = self._first_await()
            return self._run
        return self._later_await()

    def _first_await(self) -> Any:
        finished = False
        try:
            self._result = yield from self._awaitable.__await__()
            finished = True
        except (RuntimeError, IndexError) as exc:
            # A panic: an awaiter that is already waiting sees it too.
            self._error = exc
            finished = True
            raise
        finally:
            if not finished:
                # Cancelled or interrupted: later awaiters must not
                # wait forever or read a result that never came.
                self._error = RuntimeError("Async value did not finish")
            self._done = True
        return self._result

    def _later_await(self) -> Any:
        if self._run.gi_running:
            raise RuntimeError("An Async value cannot await itself")
        while not self._done:
            # Another awaiter is driving the run: hand control back to the
            # event loop until it finishes. No asyncio import: the sandbox
            # does not expose it.
            yield
        if self._error is not None:
            raise self._error
        return self._result


# Each async function and the function that stands for it as a value.
_ASYNC_FUNCTION_VALUES: dict[Any, Any] = {}


def _geno_async_function(function: Any) -> Any:
    """The value of a named *function* that gives an ``Async``.

    Its calls give a `_GenoAsync`, not a coroutine. There is one value for each
    function, so that it still equals itself.
    """
    value = _ASYNC_FUNCTION_VALUES.get(function)
    if value is None:

        def value(*args: Any, **kwargs: Any) -> Any:
            return _GenoAsync(function(*args, **kwargs))

        _ASYNC_FUNCTION_VALUES[function] = _ASYNC_FUNCTION_VALUES[value] = value
    return value


class _GenoSet:
    def __init__(self, data=None):
        self._data = data if data is not None else set()

    def __len__(self):
        return len(self._data)

    def __eq__(self, other):
        if not isinstance(other, _GenoSet):
            return False
        return self._data == other._data


# The kinds of value that hold other values.
_GENO_CONTAINERS: tuple[Any, ...] = (
    list,
    dict,
    tuple,
    Constructor,
    _GenoArray,
    _GenoMutableMap,
    _GenoVec,
    _GenoSet,
)


def set_new():
    return _GenoSet()


def set_from_list(lst):
    if not isinstance(lst, list):
        raise RuntimeError("set_from_list expects list")
    data: set[Any] = set()
    for item in lst:
        if item not in data:
            _check_collection_kind("Set", len(data) + 1)
        data.add(
            item if isinstance(item, _IMMUTABLE_COPY_TYPES) else _geno_deepcopy(item)
        )
    return _GenoSet(data)


def set_add(s, item):
    if not isinstance(s, _GenoSet):
        raise RuntimeError("set_add expects Set")
    if item not in s._data:
        _check_collection_kind("Set", len(s._data) + 1)
    s._data.add(
        item if isinstance(item, _IMMUTABLE_COPY_TYPES) else _geno_deepcopy(item)
    )
    return None


def set_remove(s, item):
    if not isinstance(s, _GenoSet):
        raise RuntimeError("set_remove expects Set")
    s._data.discard(item)
    return None


def set_contains(s, item):
    if not isinstance(s, _GenoSet):
        raise RuntimeError("set_contains expects Set")
    return item in s._data


def set_is_empty(s):
    if not isinstance(s, _GenoSet):
        raise RuntimeError("set_is_empty expects Set")
    return not s._data


def set_size(s):
    if not isinstance(s, _GenoSet):
        raise RuntimeError("set_size expects Set")
    return _require_safe_js_int(len(s._data), "set_size result")


def set_to_list(s):
    if not isinstance(s, _GenoSet):
        raise RuntimeError("set_to_list expects Set")
    _check_collection_kind("List", len(s._data))
    return sorted(s._data, key=_geno_sort_key)


def set_union(a, b):
    if not isinstance(a, _GenoSet) or not isinstance(b, _GenoSet):
        raise RuntimeError("set_union expects two Sets")
    expected = len(a._data)
    for item in b._data:
        if item not in a._data:
            expected += 1
    _check_collection_kind("Set", expected)
    data = a._data | b._data
    return _GenoSet(data)


def set_intersection(a, b):
    if not isinstance(a, _GenoSet) or not isinstance(b, _GenoSet):
        raise RuntimeError("set_intersection expects two Sets")
    return _GenoSet(a._data & b._data)


# =============================================================================
# Graphics (stubs for compiled Python mode)
# =============================================================================


def clear_screen(color):
    return None


def draw_rect(x, y, w, h, color):
    return None


def draw_rect_outline(x, y, w, h, color):
    return None


def draw_circle(x, y, radius, color):
    return None


def draw_line(x1, y1, x2, y2, color):
    return None


def draw_text(text, x, y, size, color):
    return None


def screen_width():
    return _require_safe_js_int(800, "screen_width result")


def screen_height():
    return _require_safe_js_int(600, "screen_height result")


# =============================================================================
# Input (stubs for compiled Python mode)
# =============================================================================


def is_key_down(key):
    return False


def is_key_pressed(key):
    return False


def mouse_x():
    return _require_safe_js_int(0, "mouse_x result")


def mouse_y():
    return _require_safe_js_int(0, "mouse_y result")


def is_mouse_down():
    return False


def is_mouse_clicked():
    return False


def get_text_input():
    return ""


def clear_text_input():
    return None


# =============================================================================
# Clock / Random (lazy imports to avoid sandbox violations)
# =============================================================================


def clock_now():
    _require_cap("clock", "clock_now")
    return _require_safe_js_int(int(_runtime_time.time()), "clock_now result")


def sleep_ms(ms):
    """Block for ``ms`` milliseconds. ``ms == 0`` is a yield; negative raises."""
    _require_cap("clock", "sleep_ms")
    if not isinstance(ms, int) or isinstance(ms, bool):
        raise RuntimeError(
            f"sleep_ms: expected Int milliseconds, got {type(ms).__name__}"
        )
    if ms < 0:
        raise RuntimeError(
            f"sleep_ms: negative duration not allowed ({_geno_scalar_text(ms)})"
        )
    if ms == 0:
        return None
    _geno_flush_output()
    _runtime_time.sleep(ms / 1000.0)
    return None


def random_int(lo, hi):
    _require_cap("random", "random_int")

    lo = _require_safe_js_int(lo, "random_int lower bound")
    hi = _require_safe_js_int(hi, "random_int upper bound")
    if lo > hi:
        raise RuntimeError("random_int: lower bound must be <= upper bound")
    result = _runtime_random.randint(lo, hi)  # noqa: S311
    return _require_safe_js_int(result, "random_int result")


def random_float():
    _require_cap("random", "random_float")
    return _runtime_random.random()  # noqa: S311


def _index_out_of_bounds(target: Any, index: Any) -> str:
    """The interpreter's message for an index outside ``target``."""
    # By class name: a compiled program keeps only the runtime classes it
    # uses, so `_GenoArray` may not be defined here.
    kind = {
        "str": "string",
        "bytes": "bytes",
        "bytearray": "bytes",
        "_GenoArray": "array",
        "_GenoVec": "vec",
    }.get(type(target).__name__, "list")
    return f"Index {_geno_scalar_text(index)} out of bounds for {kind} of length {len(target)}"


def _safe_index(target, index):
    """Index into a list/string/array/dict with bounds checking.

    Uses Python's native [] on the fast path (no isinstance checks)
    and translates IndexError/KeyError to RuntimeError.
    """
    try:
        return target[index]
    except IndexError:
        raise RuntimeError(_index_out_of_bounds(target, index)) from None
    except KeyError:
        raise RuntimeError(f"Key not found: {_geno_format(index)}") from None
    except TypeError:
        raise RuntimeError(
            f"Cannot index {type(target).__name__} with {type(index).__name__}"
        ) from None


def _safe_index_set(target, index, value):
    """Assign to an index with bounds checking."""
    _check_value_size(index)
    _check_value_size(value)

    if isinstance(target, _GenoArray):
        if not isinstance(index, int):
            raise RuntimeError("Array index must be integer")
        if index < 0 or index >= len(target):
            raise RuntimeError(_index_out_of_bounds(target, index))
        target._elements[index] = value
        return None

    if isinstance(target, _GenoVec):
        if not isinstance(index, int):
            raise RuntimeError("Vec index must be integer")
        if index < 0 or index >= len(target):
            raise RuntimeError(_index_out_of_bounds(target, index))
        target._elements[index] = value
        return None

    if isinstance(target, _GenoMutableMap):
        try:
            is_new_key = index not in target._data
        except TypeError:
            raise RuntimeError(
                f"MutableMap key must be hashable, got {type(index).__name__}"
            ) from None
        if is_new_key:
            _check_collection_kind("MutableMap", len(target._data) + 1)
        target._data[_geno_deepcopy(index)] = value
        return None

    if isinstance(target, dict):
        try:
            is_new_key = index not in target
        except TypeError:
            raise RuntimeError(
                f"Map key must be hashable, got {type(index).__name__}"
            ) from None
        if is_new_key:
            _check_collection_kind("Map", len(target) + 1)
        target[_geno_deepcopy(index)] = value
        return None

    try:
        target[index] = value
    except IndexError:
        raise RuntimeError(
            f"Index {_geno_scalar_text(index)} out of bounds for assignment"
        ) from None
    except TypeError:
        raise RuntimeError(
            f"Cannot assign to index of {type(target).__name__}"
        ) from None


# =============================================================================
# Recursion Limit
# =============================================================================

# Match the interpreter's default max_recursion_depth (100) with headroom
# for internal Python frames.  The limit is set by the execution host:
# - compile_and_exec injects _GENO_RECURSION_LIMIT into globals
# - ProcessSandbox worker calls sys.setrecursionlimit before exec
# The runtime prelude itself cannot import sys (blocked by sandbox).

# =============================================================================
# Typed Holes
# =============================================================================


def _typed_hole(name: str):
    """Halt execution when a typed hole is reached at runtime."""
    raise RuntimeError(f"Typed hole '?{name}' has not been filled")


# =============================================================================
# Clock Builtins
# =============================================================================


# The first second of the year 10000.
_CLOCK_FORMAT_END = 253_402_300_800


def _ts_to_utc_parts(ts):
    """Convert Unix timestamp to (Y, M, D, h, m, s) in UTC — no imports.

    The caller has checked that 0 <= ts < _CLOCK_FORMAT_END.
    """
    ts = int(ts)
    s = ts % 60
    ts //= 60
    mi = ts % 60
    ts //= 60
    h = ts % 24
    days = ts // 24
    # Days since 1970-01-01
    y = 1970
    while True:
        yd = 366 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 365
        if days < yd:
            break
        days -= yd
        y += 1
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    mdays = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    mo = 0
    while mo < 12 and days >= mdays[mo]:
        days -= mdays[mo]
        mo += 1
    return (y, mo + 1, days + 1, h, mi, s)


def _utc_parts_to_ts(y, mo, d, h, mi, s):
    """Convert UTC (Y, M, D, h, m, s) to Unix timestamp — no imports."""
    days = 0
    if y >= 1970:
        for yr in range(1970, y):
            days += 366 if (yr % 4 == 0 and (yr % 100 != 0 or yr % 400 == 0)) else 365
    else:
        for yr in range(y, 1970):
            days -= 366 if (yr % 4 == 0 and (yr % 100 != 0 or yr % 400 == 0)) else 365
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    mdays = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    for m in range(mo - 1):
        days += mdays[m]
    days += d - 1
    return float(days * 86400 + h * 3600 + mi * 60 + s)


# Directives supported by the narrow clock/datetime format/parse contract.
# See geno/std/DateTime.geno for the documented subset.
_CLOCK_DIRECTIVES = frozenset({"Y", "m", "d", "H", "M", "S", "%"})


def _validate_clock_fmt(func_name: str, fmt: str) -> None:
    """Reject any ``%X`` directive outside the documented subset so the
    compiled Python backend matches the compiled JS backend and the
    interpreter."""
    if not isinstance(fmt, str):
        raise RuntimeError(f"{func_name}: fmt must be a string")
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
    for directive in _re.findall("%(.)", fmt, _re.DOTALL):
        if directive != "%" and directive in seen:
            raise RuntimeError(
                f"clock_parse: directive '%{directive}' appears more than once "
                "in format string"
            )
        seen.add(directive)


def _is_valid_utc_parts(y: int, mo: int, d: int, h: int, mi: int, s: int) -> bool:
    if not 1 <= y <= 9999:
        return False
    if not 1 <= mo <= 12:
        return False
    if not 0 <= h <= 23:
        return False
    if not 0 <= mi <= 59:
        return False
    if not 0 <= s <= 59:
        return False
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    mdays = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return 1 <= d <= mdays[mo - 1]


def clock_format(timestamp: float, fmt: str) -> str:
    """Format Unix timestamp to string."""
    _require_cap("clock", "clock_format")
    if not isinstance(timestamp, (int, float)):
        raise RuntimeError("clock_format: timestamp must be a number")
    if timestamp < 0:
        raise RuntimeError(
            "clock_format: negative timestamps (pre-1970) are not supported"
        )
    if not timestamp < _CLOCK_FORMAT_END:  # nan too
        raise RuntimeError(
            "clock_format: timestamp must be finite and before the year 10000"
        )
    _validate_clock_fmt("clock_format", fmt)
    y, mo, d, h, mi, s = _ts_to_utc_parts(timestamp)

    def p(n, w=2):
        return str(n).zfill(w)

    # Handle %% (literal percent) first via sentinel to avoid double-replacement
    _sentinel = "\x00PCT\x00"
    result = (
        fmt.replace("%%", _sentinel)
        .replace("%Y", p(y, 4))
        .replace("%m", p(mo))
        .replace("%d", p(d))
        .replace("%H", p(h))
        .replace("%M", p(mi))
        .replace("%S", p(s))
        .replace(_sentinel, "%")
    )
    _check_string_result_size("clock_format", len(result))
    return result


def clock_parse(text: str, fmt: str):
    """Parse date string to Unix timestamp or None_."""
    _require_cap("clock", "clock_parse")
    if not isinstance(text, str):
        raise RuntimeError("clock_parse: text must be a string")
    _validate_clock_fmt("clock_parse", fmt)
    _reject_repeated_clock_directive(fmt)
    # Replace directives with placeholders, escape the rest, restore placeholders.
    # ASCII digits only: `\d` would match every Unicode decimal digit here,
    # unlike in JavaScript.
    _directives = {
        "%Y": "(?P<Y>[0-9]{4})",
        "%m": "(?P<m>[0-9]{2})",
        "%d": "(?P<d>[0-9]{2})",
        "%H": "(?P<H>[0-9]{2})",
        "%M": "(?P<M>[0-9]{2})",
        "%S": "(?P<S>[0-9]{2})",
    }
    parts = []
    i = 0
    while i < len(fmt):
        if i + 1 < len(fmt) and fmt[i : i + 2] == "%%":
            parts.append("%")
            i += 2
        elif i + 1 < len(fmt) and fmt[i : i + 2] in _directives:
            parts.append(_directives[fmt[i : i + 2]])
            i += 2
        else:
            parts.append(_re.escape(fmt[i]))
            i += 1
    pattern = "".join(parts)
    m = _re.fullmatch(pattern, text)
    if m is None:
        return None_
    g = m.groupdict()
    y = int(g.get("Y", "1970"))
    mo = int(g.get("m", "1"))
    d = int(g.get("d", "1"))
    h = int(g.get("H", "0"))
    mi = int(g.get("M", "0"))
    s = int(g.get("S", "0"))
    if not _is_valid_utc_parts(y, mo, d, h, mi, s):
        return None_
    return Some(_utc_parts_to_ts(y, mo, d, h, mi, s))


def clock_elapsed(start: float, end_time: float) -> float:
    """Difference in seconds."""
    _require_cap("clock", "clock_elapsed")
    return float(end_time) - float(start)


# =============================================================================
# Regex Builtins
# =============================================================================


_MAX_REGEX_PATTERN_LEN = 1000
_MAX_REGEX_TEXT_LEN = 10_000
_MAX_REGEX_REPEAT = _MAX_REGEX_TEXT_LEN
_MAX_REGEX_GROUP_DEPTH = 128
_BACKREF_RE = _re.compile(r"\\[1-9]|\(\?P=[A-Za-z_][A-Za-z0-9_]*\)")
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
    n = len(pattern)
    i = 0
    while i < n:
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == ")":
            j = i + 1
            while j < n and pattern[j] in (" ", "\t"):
                j += 1
            if j < n and pattern[j] in ("+", "*", "?", "{"):
                depth = 1
                k = i - 1
                while k >= 0 and depth > 0:
                    if pattern[k] == ")" and (k == 0 or pattern[k - 1] != "\\"):
                        depth += 1
                    elif pattern[k] == "(" and (k == 0 or pattern[k - 1] != "\\"):
                        depth -= 1
                    k -= 1
                group_start = k + 2
                group = pattern[group_start - 1 : i + 1]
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
_REGEX_SET_WARNING_RE = _re.compile(r"\[\^?\[|--|&&|~~|\|\|")
_REGEX_CLASS_RE = _re.compile(r"\\.|(\[\^?)((?:\\.|[^\\\]])*)\]", _re.DOTALL)
_REGEX_CLASS_ITEM_RE = _re.compile(r"(\\.|.)(?:-(\\.|.))?", _re.DOTALL)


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
    return _re.compile(pattern)


def regex_match(pattern: str, text: str):
    """Return first match or None_."""
    _require_cap("regex", "regex_match")
    _validate_regex_pattern(pattern, "regex_match")
    _validate_regex_text(text, "regex_match")
    try:
        m = _compile_regex(pattern).search(text)
    except (_re.error, OverflowError) as e:
        raise RuntimeError(f"regex_match: invalid pattern: {e}")
    if m is None:
        return None_
    return Some(m.group())


def regex_find_all(pattern: str, text: str) -> list:
    """Return all matches."""
    _require_cap("regex", "regex_find_all")
    _validate_regex_pattern(pattern, "regex_find_all")
    _validate_regex_text(text, "regex_find_all")
    try:
        result: list[str] = []
        for match in _compile_regex(pattern).finditer(text):
            value = match.group()
            _check_string_result_size("regex_find_all", len(value))
            _check_collection_kind("List", len(result) + 1)
            result.append(value)
        return result
    except (_re.error, OverflowError) as e:
        raise RuntimeError(f"regex_find_all: invalid pattern: {e}")


def _expand_regex_replacement(
    replacement: str, match: Any, total_before: int
) -> tuple[str, int]:
    pieces: list[str] = []
    literal: list[str] = []
    added = 0

    def flush_literal() -> None:
        nonlocal added
        if not literal:
            return
        value = "".join(literal)
        _check_string_result_size("regex_replace", total_before + added + len(value))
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
            _check_string_result_size(
                "regex_replace", total_before + added + len(value)
            )
            pieces.append(value)
            added += len(value)
            i = end
            continue
        literal.append(replacement[i])
        i += 1
    flush_literal()
    return "".join(pieces), added


def _bounded_regex_replace(pattern: str, replacement: str, text: str) -> str:
    compiled = _compile_regex(pattern)
    pieces: list[str] = []
    total = 0
    last_end = 0
    for match in compiled.finditer(text):
        prefix_size = match.start() - last_end
        _check_string_result_size("regex_replace", total + prefix_size)
        expanded, expanded_size = _expand_regex_replacement(
            replacement, match, total + prefix_size
        )
        total += prefix_size + expanded_size
        pieces.append(text[last_end : match.start()])
        pieces.append(expanded)
        last_end = match.end()
    tail_size = len(text) - last_end
    _check_string_result_size("regex_replace", total + tail_size)
    pieces.append(text[last_end:])
    return "".join(pieces)


def regex_replace(pattern: str, replacement: str, text: str) -> str:
    """Replace all matches."""
    _require_cap("regex", "regex_replace")
    _validate_regex_pattern(pattern, "regex_replace")
    _validate_regex_text(replacement, "regex_replace", "replacement")
    _validate_regex_text(text, "regex_replace")
    try:
        return _bounded_regex_replace(pattern, replacement, text)
    except (_re.error, OverflowError) as e:
        raise RuntimeError(f"regex_replace: invalid pattern: {e}")


# =============================================================================
# JSON Builtins
# =============================================================================

_MAX_JSON_NESTING_DEPTH = 128


def _validate_json_nesting(text: str) -> None:
    """Reject excessive JSON nesting without host-recursion dependence."""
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


@dataclass(frozen=True, repr=False)
class JsonString(Constructor):
    __slots__ = ("value",)
    value: str


@dataclass(frozen=True, repr=False)
class JsonInt(Constructor):
    __slots__ = ("value",)
    value: int


@dataclass(frozen=True, repr=False)
class JsonFloat(Constructor):
    __slots__ = ("value",)
    value: float


@dataclass(frozen=True, repr=False)
class JsonBool(Constructor):
    __slots__ = ("value",)
    value: bool


@dataclass(frozen=True, repr=False)
class JsonNull(Constructor):
    __slots__ = ()
    pass


@dataclass(frozen=True, repr=False)
class JsonArray(Constructor):
    __slots__ = ("items",)
    items: list

    def __eq__(self, other: Any) -> Any:
        if type(other) is not type(self):
            return NotImplemented
        try:
            return self.items == other.items
        except RecursionError:
            return _geno_deep_equal(self, other)


@dataclass(frozen=True, repr=False)
class JsonObject(Constructor):
    __slots__ = ("entries",)
    entries: list

    def __eq__(self, other: Any) -> Any:
        if type(other) is not type(self):
            return NotImplemented
        try:
            return self.entries == other.entries
        except RecursionError:
            return _geno_deep_equal(self, other)


def _python_to_json_value(obj):
    """Convert a Python object (from json.loads) to a compiled JsonValue."""
    if obj is None:
        return JsonNull()
    if isinstance(obj, bool):
        return JsonBool(obj)
    if isinstance(obj, int):
        return JsonInt(obj)
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("json_parse: non-finite JSON number")
        return JsonFloat(obj)
    if isinstance(obj, str):
        _check_collection_kind("String", len(obj))
        return JsonString(obj)
    if isinstance(obj, list):
        _check_collection_kind("List", len(obj))
        return JsonArray([_python_to_json_value(item) for item in obj])
    if isinstance(obj, dict):
        _check_collection_kind("Map", len(obj))
        return JsonObject(
            [
                (_check_collection_size(k), _python_to_json_value(v))
                for k, v in obj.items()
            ]
        )
    raise RuntimeError(f"json_parse: unsupported JSON value type: {type(obj).__name__}")


def _json_value_to_python(value, *, keep_last: bool = False):
    """Convert a compiled JsonValue back to a Python object for json.dumps."""
    return _geno_unwind(_json_value_walk(value, keep_last))


def _json_value_walk(value: Any, keep_last: bool) -> Any:
    if isinstance(value, JsonNull):
        return None
    if isinstance(value, (JsonBool, JsonInt, JsonString)):
        return value.value
    if isinstance(value, JsonFloat):
        if not math.isfinite(value.value):
            raise RuntimeError("json_stringify: JsonFloat must be finite")
        return value.value
    if isinstance(value, JsonArray):
        items = []
        for item in value.items:
            items.append((yield _json_value_walk(item, keep_last)))
        return items
    if isinstance(value, JsonObject):
        entries = dict(value.entries).items() if keep_last else value.entries
        result = {}
        for key, item in entries:
            result[key] = yield _json_value_walk(item, keep_last)
        return result
    raise RuntimeError(
        f"json_stringify: expected JsonValue, got {type(value).__name__}"
    )


# JSON.stringify ignores indentation past 10 spaces. Clamp to match, which also
# keeps the indent from multiplying the size of the output.
_JSON_MAX_INDENT = 10
# Size bound for anything the bounds do not model (including types json.dumps
# rejects); it forces the exact streaming path, which raises json's own error.
_JSON_SIZE_UNKNOWN = 1 << 62
# The json module recurses in the host: a value nested deeper is written by
# ``_geno_json_text``.
_JSON_HOST_DEPTH = 200


def _json_size_bounds(
    obj: Any, pretty: bool, ensure_ascii: bool
) -> tuple[int, int, int, int, int]:
    """Bound the length of ``obj``'s JSON encoding without building it.

    Returns ``(min_chars, max_chars, lines, indent_units, depth)``, the last one
    being how deep lists and dicts nest in ``obj``. At nesting depth
    ``d`` with indent width ``w`` the encoding is at least
    ``min_chars + w * (indent_units + d * lines)`` characters and at most the
    same with ``max_chars``. Only scalar text is inexact (string escapes and
    number digits). Mirrors ``geno.builtins._json_size_bounds`` without its
    shared-subtree cache: the sandbox has no id(), and the converted value here
    is already a tree.
    """
    # An escape is at most 6 characters; with ensure_ascii an astral character
    # becomes a 12-character surrogate pair.
    escape_width = 12 if ensure_ascii else 6
    if isinstance(obj, (list, dict)):
        bounds: tuple[int, int, int, int, int] = _geno_unwind(
            _json_container_bounds(obj, pretty, escape_width)
        )
        return bounds
    # A scalar encodes the same at the top level as inside a compact list.
    min_chars, max_chars, *_ = _geno_unwind(
        _json_container_bounds([obj], False, escape_width)
    )
    return min_chars - 2, max_chars - 2, 0, 0, 0


def _json_container_bounds(obj: Any, pretty: bool, escape_width: int) -> Any:
    """``_json_size_bounds`` for a list or dict, as a walk for ``_geno_unwind``."""
    count = len(obj)
    if count == 0:
        return 2, 2, 0, 0, 1
    # Brackets and commas, plus a newline before each item and the close.
    min_chars = max_chars = 2 + (count - 1) + (count + 1 if pretty else 0)
    lines = count + 1 if pretty else 0
    indent_units = count if pretty else 0
    depth = 0
    children = obj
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
            nested = yield _json_container_bounds(child, pretty, escape_width)
            child_min, child_max, child_lines, child_units, child_depth = nested
            min_chars += child_min
            max_chars += child_max
            # Children sit one level deeper than this container.
            lines += child_lines
            indent_units += child_units + child_lines
            if child_depth > depth:
                depth = child_depth
        else:
            max_chars += _JSON_SIZE_UNKNOWN
    return min_chars, max_chars, lines, indent_units, depth + 1


# A UTF-16 surrogate code point. A Python str holds an astral character as one
# code point, so every surrogate in one is unpaired.
_GENO_LONE_SURROGATE_RE = _re.compile(r"[\ud800-\udfff]")


def _require_utf8_text(func_name: str, text: str) -> None:
    """Reject text that has no UTF-8 encoding, before the host fails on it."""
    lone = _GENO_LONE_SURROGATE_RE.search(text)
    if lone is not None:
        raise RuntimeError(
            f"{func_name}: text contains the unpaired surrogate "
            f"U+{ord(lone.group()):04X}, which UTF-8 cannot encode"
        )


def _geno_escape_lone_surrogates(text: str) -> str:
    """JSON *text* with each lone surrogate written as ``\\udxxx``.

    Well-formed ``JSON.stringify`` escapes an unpaired surrogate in lowercase
    hex and writes every other non-ASCII character as it is; ``json.dumps``
    with ``ensure_ascii=False`` writes the surrogate itself. Escaping it here
    makes the Python backends write what JavaScript writes. (A copy lives in
    geno/builtins.py.)
    """
    if _GENO_LONE_SURROGATE_RE.search(text) is None:
        return text
    return _GENO_LONE_SURROGATE_RE.sub(
        lambda match: "\\u" + f"{ord(match.group()):04x}", text
    )


def _json_dumps_under_limit(
    func_name: str, obj: Any, *, indent: int | None = None, ensure_ascii: bool = True
) -> str:
    """``json.dumps`` that fails before building output over the size cap.

    A subtree shared by reference is written once per occurrence, so a small
    value can encode to an arbitrarily large string. Bound the size first and
    stream the encoding only when the bounds cannot decide. Without
    ``ensure_ascii`` a lone surrogate is escaped, as JavaScript does.
    """
    try:
        text = _json_dumps_bounded(func_name, obj, indent, ensure_ascii)
    except ValueError as error:
        if not _geno_is_int_digit_limit_error(error):
            raise
        # An Int with more digits than CPython writes: write the same JSON
        # with every int in pieces, leaving the process-wide limit alone.
        text = _geno_json_text(func_name, obj, indent, ensure_ascii)
    if ensure_ascii:
        return text
    escaped = _geno_escape_lone_surrogates(text)
    if len(escaped) != len(text):
        _check_string_result_size(func_name, len(escaped))
    return escaped


def _geno_json_text(
    func_name: str, obj: Any, indent: int | None, ensure_ascii: bool
) -> str:
    """``json.dumps(obj)`` as ``_json_dumps_bounded`` calls it, with each int
    written by ``_geno_int_text`` and no limit to the nesting.

    The json module writes an int with ``int.__repr__``, which CPython
    refuses past its digit limit and which no public hook replaces, and it
    recurses in the host, so the rare value that needs this is written here,
    the json module's way. Fails as soon as the text passes the size limit.
    """
    import json as _json

    size = 0
    parts: list[str] = []
    encode = _json.JSONEncoder(ensure_ascii=ensure_ascii, allow_nan=False).encode

    def write(part: str) -> None:
        nonlocal size
        size += len(part)
        _check_string_result_size(func_name, size)
        parts.append(part)

    def write_leaf(value: Any) -> None:
        write(_geno_int_text(value) if type(value) is int else encode(value))

    if isinstance(obj, (list, tuple, dict)):
        unit = None if indent is None else " " * indent
        _geno_unwind(_geno_json_walk(obj, unit, 0, write, write_leaf))
    else:
        write_leaf(obj)
    return "".join(parts)


def _geno_json_walk(
    obj: Any, indent: Any, level: int, write: Any, write_leaf: Any
) -> Any:
    """Write a list or dict, as a walk for ``_geno_unwind``."""
    nesting = (list, tuple, dict)
    is_object = isinstance(obj, dict)
    if not obj:
        write("{}" if is_object else "[]")
        return
    write("{" if is_object else "[")
    inner = "" if indent is None else "\n" + indent * (level + 1)
    separator = inner
    for item in obj.items() if is_object else obj:
        if separator:
            write(separator)
        separator = "," + inner
        if is_object:
            key, item = item
            # A key that is not a str is written as the json module writes it.
            if not isinstance(key, str):
                write('"')
                write_leaf(key)
                write('"')
            else:
                write_leaf(key)
            write(":" if indent is None else ": ")
        if isinstance(item, nesting):
            yield _geno_json_walk(item, indent, level + 1, write, write_leaf)
        else:
            write_leaf(item)
    if indent is not None:
        write("\n" + indent * level)
    write("}" if is_object else "]")


def _json_dumps_bounded(
    func_name: str, obj: Any, indent: int | None, ensure_ascii: bool
) -> str:
    """``_json_dumps_under_limit`` before lone surrogates are escaped."""
    import json as _json

    separators = (",", ":") if indent is None else (",", ": ")
    min_chars, max_chars, _, indent_units, depth = _json_size_bounds(
        obj, indent is not None, ensure_ascii
    )
    indentation = (indent or 0) * indent_units
    if depth > _JSON_HOST_DEPTH:
        _check_string_result_size(func_name, min_chars + indentation)
        return _geno_json_text(func_name, obj, indent, ensure_ascii)
    if max_chars + indentation <= _MAX_COLLECTION_SIZE:
        return _json.dumps(
            obj,
            indent=indent,
            separators=separators,
            ensure_ascii=ensure_ascii,
            allow_nan=False,
        )
    _check_string_result_size(func_name, min_chars + indentation)
    encoder = _json.JSONEncoder(
        indent=indent,
        separators=separators,
        ensure_ascii=ensure_ascii,
        allow_nan=False,
    )
    size = 0
    chunks = []
    for chunk in encoder.iterencode(obj):
        size += len(chunk)
        _check_string_result_size(func_name, size)
        chunks.append(chunk)
    return "".join(chunks)


def _reject_json_constant(name: str) -> None:
    raise ValueError(f"Invalid JSON constant: {name}")


def _geno_json_int(text: str) -> int:
    """A JSON integer literal as an int, past CPython's digit limit too.

    A literal with more digits than any Int within ``_MAX_INTEGER_BITS`` has
    is refused before any work: it is at least ``10 ** (n - 1)``, which
    needs more than ``3 * (n - 1)`` bits. The rest are read in pieces.
    (geno/builtins.py ``_json_int`` is the interpreter's copy.)
    """
    digits = text.lstrip("-")
    if 3 * (len(digits) - 1) >= _MAX_INTEGER_BITS:
        raise RuntimeError(
            f"Integer exceeds maximum size (more than {_MAX_INTEGER_BITS} bits)"
        )
    value = _geno_int_from_digits(digits)
    if value.bit_length() > _MAX_INTEGER_BITS:
        raise RuntimeError(f"Integer exceeds maximum size ({value.bit_length()} bits)")
    return -value if text.startswith("-") else value


def _geno_int_from_digits(digits: str) -> int:
    """The int a run of decimal digits writes, read in halves."""
    if len(digits) <= 600:
        return int(digits)
    half = len(digits) // 2
    scale: int = 10**half
    return _geno_int_from_digits(digits[:-half]) * scale + _geno_int_from_digits(
        digits[-half:]
    )


def _json_error_text(error: Exception) -> str:
    """The text of a JSON parse error, the same on every Python version.

    Python 3.13 names a trailing comma where 3.12 reports the missing value.
    """
    import json as _json

    if isinstance(error, _json.JSONDecodeError):
        close, kind = {
            "Expecting value": ("]", "array"),
            "Expecting property name enclosed in double quotes": ("}", "object"),
        }.get(error.msg, ("", ""))
        before = error.doc[: error.pos].rstrip(" \t\n\r")
        if close and error.doc.startswith(close, error.pos) and before.endswith(","):
            message = f"Illegal trailing comma before end of {kind}"
            error = _json.JSONDecodeError(message, error.doc, len(before) - 1)
    return str(error)


def json_parse(text: str):
    """Parse a JSON string into a JsonValue."""
    import json as _json

    try:
        _validate_json_nesting(text)
        try:
            obj = _json.loads(text, parse_constant=_reject_json_constant)
        except ValueError as error:
            if not _geno_is_int_digit_limit_error(error):
                raise
            # An integer literal past CPython's digit limit, as json_encode
            # writes a long Int: read the text again, every int in pieces.
            obj = _json.loads(
                text, parse_constant=_reject_json_constant, parse_int=_geno_json_int
            )
        value = _python_to_json_value(obj)
    except (ValueError, RecursionError) as e:
        return _check_collection_size(Err(_json_error_text(e)))
    return _check_collection_size(Ok(value))


def json_stringify(value, _keep_last: bool = False) -> str:
    """Convert a JsonValue to a JSON string."""
    _check_collection_size(value)
    obj = _json_value_to_python(value, keep_last=_keep_last)
    return _json_dumps_under_limit("json_stringify", obj)


def json_stringify_pretty(value, indent, _keep_last: bool = False) -> str:
    """Pretty-print a JsonValue. ``indent <= 0`` returns compact form.

    Indents above 10 print as 10, matching JavaScript's JSON.stringify.
    Object key ordering matches JsonObject insertion order (no sorting).
    """
    if not isinstance(indent, int) or isinstance(indent, bool):
        raise RuntimeError(
            f"json_stringify_pretty: indent must be Int, got {type(indent).__name__}"
        )
    _check_collection_size(value)
    obj = _json_value_to_python(value, keep_last=_keep_last)
    return _json_dumps_under_limit(
        "json_stringify_pretty",
        obj,
        indent=min(indent, _JSON_MAX_INDENT) if indent > 0 else None,
        ensure_ascii=False,
    )


# -----------------------------------------------------------------------------
# Typed JSON (proposal 0021): json_decode and json_encode.
#
# The compiler passes each call the codec of its type (geno/json_shape.py): a
# shape and the user types it reaches. Decoding is json_parse followed by a
# walk of the JsonValue tree and the shape together; encoding is the reverse
# walk followed by json_stringify. Parsing, size limits and number rules are
# therefore json_parse's and json_stringify's.
#
# The interpreter runs the same walk over its own values: everything that
# depends on how a value is represented goes through an ops object.
# -----------------------------------------------------------------------------

# (Defining type scope, constructor name) -> runtime class.
_GENO_JSON_CTORS: dict = {
    ("", "HttpResponse"): HttpResponse,
    ("", "HttpRequest"): HttpRequest,
    ("", "ProcessResult"): ProcessResult,
    ("", "FileKindFile"): FileKindFile,
    ("", "FileKindDirectory"): FileKindDirectory,
    ("", "FileKindSymlink"): FileKindSymlink,
    ("", "FileKindOther"): FileKindOther,
    ("", "FileMetadata"): FileMetadata,
}
# (Defining type scope, constructor name, field name) -> zero-arg default factory.
_GENO_FIELD_DEFAULTS: dict = {}
_GENO_JSON_KINDS = {
    "JsonString": "String",
    "JsonInt": "Int",
    "JsonFloat": "Float",
    "JsonBool": "Bool",
    "JsonNull": "null",
    "JsonArray": "array",
    "JsonObject": "object",
}


class _GenoJsonMismatch(Exception):
    """A JSON value does not have the form its type requires."""


class _GenoJsonOps:
    """How compiled Python represents the values the walk reads and builds."""

    def tag(self, node: Any) -> Any:
        return type(node).__name__

    def get(self, value: Any, name: Any) -> Any:
        return get_field(value, name)

    def node(self, tag: Any, *values) -> Any:
        return _GENO_JSON_NODES[tag](*values)

    def unit(self) -> Any:
        return None

    def none(self) -> Any:
        return None_

    def some(self, value: Any) -> Any:
        return Some(value)

    def ok(self, value: Any) -> Any:
        return Ok(value)

    def err(self, value: Any) -> Any:
        return Err(value)

    def array(self, items: Any) -> Any:
        return array_from_list(items)

    def vec(self, items: Any) -> Any:
        return vec_from_list(items)

    def set(self, items: Any) -> Any:
        return set_from_list(items)

    def map(self, pairs: Any) -> Any:
        return _map_literal(pairs)

    def make(self, scope: Any, constructor: Any, fields: Any, values: Any) -> Any:
        return _GENO_JSON_CTORS[scope, constructor](*values)

    def default_value(self, scope: Any, constructor: Any, field_name: Any) -> Any:
        return _GENO_FIELD_DEFAULTS[scope, constructor, field_name]()

    def is_variant(self, value: Any, constructor: Any, scope: Any = "") -> Any:
        if constructor == "None":
            return isinstance(value, _None)
        known = _GENO_JSON_BUILTIN_VARIANTS.get(constructor)
        if known is None:
            known = _GENO_JSON_CTORS[scope, constructor]
        return isinstance(value, known)

    def array_items(self, value: Any) -> Any:
        return array_to_list(value)

    def vec_items(self, value: Any) -> Any:
        return vec_to_list(value)

    def set_items(self, value: Any) -> Any:
        return set_to_list(value)

    def map_pairs(self, value: Any) -> Any:
        return map_entries(value)

    def extern_size(self, kind: Any, size: Any) -> None:
        """Bound a container an extern's host returned (proposal 0025)."""
        _check_collection_kind(kind, size)

    def extern_int(self, value: Any) -> None:
        """Bound an Int an extern's host returned (proposal 0025)."""
        _require_int_bit_limit(value)


_GENO_JSON_NODES = {
    "JsonString": JsonString,
    "JsonInt": JsonInt,
    "JsonFloat": JsonFloat,
    "JsonBool": JsonBool,
    "JsonNull": JsonNull,
    "JsonArray": JsonArray,
    "JsonObject": JsonObject,
}
_GENO_JSON_BUILTIN_VARIANTS = {"Some": Some, "Ok": Ok, "Err": Err}
_GENO_JSON_OPS = _GenoJsonOps()


def _geno_json_quote(text: Any) -> Any:
    """*text* as a JSON string in a message, as ``JSON.stringify`` writes it."""
    import json as _json

    return _geno_escape_lone_surrogates(_json.dumps(text, ensure_ascii=False))


def _geno_json_path(path: Any) -> Any:
    parts = []
    while path is not None:
        path, segment = path
        parts.append(segment)
    parts.reverse()
    return "$" + "".join(parts)


def _geno_json_key(key: Any) -> Any:
    if key.isascii() and key.isidentifier():
        return "." + key
    return "[" + _geno_json_quote(key) + "]"


def _geno_json_fail(path: Any, message: Any) -> Any:
    raise _GenoJsonMismatch(_geno_json_path(path) + ": " + message)


def _geno_json_expected(path: Any, wanted: Any, tag: Any) -> Any:
    _geno_json_fail(path, "expected " + wanted + ", got " + _GENO_JSON_KINDS[tag])


def _geno_json_one_of(names: Any) -> Any:
    return "one of " + ", ".join(_geno_json_quote(name) for name in names)


def _geno_json_object(node: Any, ops: Any) -> Any:
    """A JsonObject's entries as a dict (json_parse keeps the last duplicate)."""
    entries = {}
    for key, value in ops.get(node, "entries"):
        entries[key] = value
    return entries


_MAX_JSON_DECODE_DEPTH = 320


def _geno_json_fields(
    entries: Any,
    fields: Any,
    types: Any,
    path: Any,
    ops: Any,
    visit: Any,
    depth: int,
    scope: Any,
    constructor: Any,
    reject_unknown: bool,
    is_union: bool,
) -> Any:
    if reject_unknown:
        known = {field[2] for field in fields}
        if is_union:
            known.add("type")
        for key in entries:
            if key not in known:
                _geno_json_fail(path, "unknown field " + _geno_json_quote(key))
    values = []
    for geno_name, shape, wire_name, has_default in fields:
        if wire_name in entries:
            values.append(
                _geno_json_from(
                    entries[wire_name],
                    shape,
                    types,
                    (path, _geno_json_key(wire_name)),
                    ops,
                    visit,
                    depth,
                )
            )
        elif has_default:
            visit(depth, True)
            values.append(ops.default_value(scope, constructor, geno_name))
        elif shape[0] == "option":
            # An absent field is an absent value.
            visit(depth, True)
            values.append(ops.none())
        else:
            _geno_json_fail(path, "missing field " + _geno_json_quote(wire_name))
    return values


def _geno_json_from(
    node: Any,
    shape: Any,
    types: Any,
    path: Any,
    ops: Any,
    visit: Any,
    depth: int,
) -> Any:
    """The value of the type *shape* describes that the JsonValue *node* is."""
    visit(depth, False)
    depth += 1
    kind = shape[0]
    tag = ops.tag(node)
    if kind == "json":
        return node
    if kind == "string":
        if tag != "JsonString":
            _geno_json_expected(path, "String", tag)
        return ops.get(node, "value")
    if kind == "int":
        if tag != "JsonInt":
            _geno_json_expected(path, "Int", tag)
        return ops.get(node, "value")
    if kind == "float":
        if tag == "JsonFloat":
            return ops.get(node, "value")
        if tag != "JsonInt":
            _geno_json_expected(path, "Float", tag)
        try:
            return float(ops.get(node, "value"))
        except OverflowError:
            _geno_json_fail(path, "expected Float, got an Int out of its range")
    if kind == "bool":
        if tag != "JsonBool":
            _geno_json_expected(path, "Bool", tag)
        return ops.get(node, "value")
    if kind == "unit":
        if tag != "JsonNull":
            _geno_json_expected(path, "null", tag)
        return ops.unit()
    if kind == "option":
        if tag == "JsonNull":
            return ops.none()
        visit(depth, True)
        return ops.some(_geno_json_from(node, shape[1], types, path, ops, visit, depth))
    if kind in ("list", "array", "vec", "set"):
        if tag != "JsonArray":
            _geno_json_expected(path, "array", tag)
        items = [
            _geno_json_from(
                item, shape[1], types, (path, "[" + str(index) + "]"), ops, visit, depth
            )
            for index, item in enumerate(ops.get(node, "items"))
        ]
        if kind == "list":
            return items
        if kind == "array":
            return ops.array(items)
        if kind == "vec":
            return ops.vec(items)
        return ops.set(items)
    if kind == "tuple":
        if tag != "JsonArray":
            _geno_json_expected(path, "array", tag)
        items = ops.get(node, "items")
        if len(items) != len(shape[1]):
            _geno_json_fail(
                path,
                "expected an array of "
                + str(len(shape[1]))
                + " items, got "
                + str(len(items)),
            )
        return tuple(
            _geno_json_from(
                item,
                item_shape,
                types,
                (path, "[" + str(index) + "]"),
                ops,
                visit,
                depth,
            )
            for index, (item, item_shape) in enumerate(zip(items, shape[1]))
        )
    if kind == "map":
        if tag != "JsonObject":
            _geno_json_expected(path, "object", tag)
        return ops.map(
            [
                (
                    key,
                    _geno_json_from(
                        value,
                        shape[1],
                        types,
                        (path, _geno_json_key(key)),
                        ops,
                        visit,
                        depth,
                    ),
                )
                for key, value in _geno_json_object(node, ops).items()
            ]
        )
    if kind == "result":
        entries = _geno_json_object(node, ops) if tag == "JsonObject" else {}
        if ("ok" in entries) == ("err" in entries):
            _geno_json_fail(path, 'expected an object with "ok" or "err"')
        if "ok" in entries:
            return ops.ok(
                _geno_json_from(
                    entries["ok"], shape[1], types, (path, ".ok"), ops, visit, depth
                )
            )
        return ops.err(
            _geno_json_from(
                entries["err"], shape[2], types, (path, ".err"), ops, visit, depth
            )
        )
    described = types[shape[1]]
    if described[0] == "enum":
        if tag != "JsonString":
            _geno_json_expected(path, "String", tag)
        name = ops.get(node, "value")
        for constructor, wire_tag in described[1]:
            if wire_tag == name:
                return ops.make(shape[2], constructor, (), [])
        _geno_json_fail(
            path,
            "expected "
            + _geno_json_one_of([wire_tag for _, wire_tag in described[1]])
            + ", got "
            + _geno_json_quote(name),
        )
    if tag != "JsonObject":
        _geno_json_expected(path, "object", tag)
    entries = _geno_json_object(node, ops)
    if described[0] == "record":
        return ops.make(
            shape[2],
            described[1],
            described[2],
            _geno_json_fields(
                entries,
                described[2],
                types,
                path,
                ops,
                visit,
                depth,
                shape[2],
                described[1],
                described[3],
                False,
            ),
        )
    if "type" not in entries:
        _geno_json_fail(path, 'missing field "type"')
    chosen = entries["type"]
    type_path = (path, ".type")
    if ops.tag(chosen) != "JsonString":
        _geno_json_expected(type_path, "String", ops.tag(chosen))
    name = ops.get(chosen, "value")
    for constructor, wire_tag, fields in described[1]:
        if wire_tag == name:
            return ops.make(
                shape[2],
                constructor,
                fields,
                _geno_json_fields(
                    entries,
                    fields,
                    types,
                    path,
                    ops,
                    visit,
                    depth,
                    shape[2],
                    constructor,
                    described[2],
                    True,
                ),
            )
    _geno_json_fail(
        type_path,
        "expected "
        + _geno_json_one_of([wire_tag for _, wire_tag, _ in described[1]])
        + ", got "
        + _geno_json_quote(name),
    )


def _geno_json_container_depth(depth: int) -> int:
    if depth >= _MAX_JSON_NESTING_DEPTH:
        raise RuntimeError(
            "json_encode: value nested too deeply (max "
            + str(_MAX_JSON_NESTING_DEPTH)
            + ")"
        )
    return depth + 1


def _geno_json_reserve_value(value: Any, depth: int, ops: Any, reserve: Any) -> None:
    """Bound a raw JsonValue, whose children have no separate codec shapes."""
    tag = ops.tag(value)
    if tag == "JsonArray":
        depth = _geno_json_container_depth(depth)
        items = ops.get(value, "items")
        reserve(2 + max(0, len(items) - 1))
        for item in items:
            _geno_json_reserve_value(item, depth, ops, reserve)
    elif tag == "JsonObject":
        depth = _geno_json_container_depth(depth)
        entries = ops.get(value, "entries")
        last_values = dict(entries)
        reserve(2 + max(0, len(last_values) - 1))
        for key, item in last_values.items():
            reserve(len(key) + 3)
            _geno_json_reserve_value(item, depth, ops, reserve)
    elif tag == "JsonString":
        reserve(len(ops.get(value, "value")) + 2)
    elif tag == "JsonBool":
        reserve(4 if ops.get(value, "value") else 5)
    elif tag == "JsonNull":
        reserve(4)
    else:
        reserve(1)


def _geno_json_to(
    value: Any, shape: Any, types: Any, depth: Any, ops: Any, reserve: Any
) -> Any:
    """The JsonValue of *value*, a value of the type *shape* describes."""
    # Some wrappers do not add JSON nesting. Unwrap them without adding
    # Python frames, including when a recursive field has several wrappers.
    while shape[0] == "option":
        if ops.is_variant(value, "None"):
            reserve(4)
            return ops.node("JsonNull")
        reserve(0)
        value = ops.get(value, "value")
        shape = shape[1]
    kind = shape[0]
    if kind == "json":
        _geno_json_reserve_value(value, depth, ops, reserve)
        return value
    if kind == "string":
        reserve(len(value) + 2)
        return ops.node("JsonString", value)
    if kind == "int":
        reserve(1)
        return ops.node("JsonInt", value)
    if kind == "float":
        reserve(1)
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            raise RuntimeError("json_encode: a Float must be finite")
        return ops.node("JsonFloat", number)
    if kind == "bool":
        reserve(4 if value else 5)
        return ops.node("JsonBool", value)
    if kind == "unit":
        reserve(4)
        return ops.node("JsonNull")
    if kind == "unknown":
        raise RuntimeError("json_encode: value is not of its declared type")
    if kind != "ref":
        depth = _geno_json_container_depth(depth)
    if kind in ("list", "array", "vec", "set"):
        if kind == "array":
            value = ops.array_items(value)
        elif kind == "vec":
            value = ops.vec_items(value)
        elif kind == "set":
            value = ops.set_items(value)
        reserve(2 + max(0, len(value) - 1))
        return ops.node(
            "JsonArray",
            [
                _geno_json_to(item, shape[1], types, depth, ops, reserve)
                for item in value
            ],
        )
    if kind == "tuple":
        reserve(2 + max(0, len(shape[1]) - 1))
        return ops.node(
            "JsonArray",
            [
                _geno_json_to(item, item_shape, types, depth, ops, reserve)
                for item, item_shape in zip(value, shape[1])
            ],
        )
    if kind == "map":
        pairs = ops.map_pairs(value)
        reserve(2 + max(0, len(pairs) - 1))
        map_entries = []
        for key, item in pairs:
            reserve(len(key) + 3)
            map_entries.append(
                (key, _geno_json_to(item, shape[1], types, depth, ops, reserve))
            )
        return ops.node("JsonObject", map_entries)
    if kind == "result":
        if ops.is_variant(value, "Ok"):
            reserve(7)  # Object brackets, "ok", and a colon.
            inner = _geno_json_to(
                ops.get(value, "value"), shape[1], types, depth, ops, reserve
            )
            return ops.node("JsonObject", [("ok", inner)])
        reserve(8)
        inner = _geno_json_to(
            ops.get(value, "error"), shape[2], types, depth, ops, reserve
        )
        return ops.node("JsonObject", [("err", inner)])
    described = types[shape[1]]
    if described[0] == "enum":
        for constructor, wire_tag in described[1]:
            if ops.is_variant(value, constructor, shape[2]):
                reserve(len(wire_tag) + 2)
                return ops.node("JsonString", wire_tag)
        raise RuntimeError("json_encode: value is not of its declared type")
    depth = _geno_json_container_depth(depth)
    if described[0] == "record":
        variants = ((described[1], "", described[2]),)
        entries: Any = []
    else:
        variants = described[1]
        entries = None
    for constructor, wire_tag, fields in variants:
        if not ops.is_variant(value, constructor, shape[2]):
            continue
        if entries is None:
            reserve(2 + len(fields) + 7 + len(wire_tag) + 2)
            entries = [("type", ops.node("JsonString", wire_tag))]
        else:
            reserve(2 + max(0, len(fields) - 1))
        for geno_name, field_shape, wire_name, _has_default in fields:
            reserve(len(wire_name) + 3)
            entries.append(
                (
                    wire_name,
                    _geno_json_to(
                        ops.get(value, geno_name),
                        field_shape,
                        types,
                        depth,
                        ops,
                        reserve,
                    ),
                )
            )
        return ops.node("JsonObject", entries)
    raise RuntimeError("json_encode: value is not of its declared type")


def _geno_json_reserve(name: Any, check_size: Any, step: Any) -> Any:
    """Bound compact output as the encoder walks it, including shared values.

    Each occurrence contributes to the output even if it shares its input.
    Measure the lower bound before allocating each JSON node. The serializer
    still checks the exact size, including escaping and optional indentation.
    """
    total = 0

    def reserve(size: Any) -> None:
        nonlocal total
        total += size
        if step is not None:
            step()
        if check_size is None:
            _check_string_result_size(name, total)
        else:
            check_size(total)

    return reserve


def _geno_json_codec(name: Any, shape: Any, types: Any) -> Any:
    if shape is None:
        raise RuntimeError(
            name + " needs the type it works on: call it directly, in checked code"
        )
    # The interpreter passes a mapping; compiled code passes constant pairs.
    return shape, dict(types) if types is not None else {}


def json_decode(
    text: Any,
    shape: Any = None,
    types: Any = None,
    _ops: Any = None,
    _parse: Any = None,
    _check_size: Any = None,
    _step: Any = None,
) -> Any:
    """Decode JSON *text* as the type the call's codec describes."""
    shape, types = _geno_json_codec("json_decode", shape, types)
    ops = _GENO_JSON_OPS if _ops is None else _ops
    parsed = (json_parse if _parse is None else _parse)(text)
    if not ops.is_variant(parsed, "Ok"):
        return parsed
    extra_values = 0

    def visit(depth: int, extra: bool) -> None:
        nonlocal extra_values
        if depth >= _MAX_JSON_DECODE_DEPTH:
            _geno_json_fail(None, "decoded value nested too deeply")
        if _step is not None:
            _step()
        if extra:
            # Some wrappers and defaulted fields have no JSON node of their own.
            extra_values += 1
            if _check_size is None:
                _check_collection_kind("Decoded JSON", extra_values)
            else:
                _check_size(extra_values)

    try:
        value = _geno_json_from(
            ops.get(parsed, "value"), shape, types, None, ops, visit, 0
        )
    except _GenoJsonMismatch as mismatch:
        return ops.err(str(mismatch))
    return ops.ok(value)


def json_encode(
    value: Any,
    shape: Any = None,
    types: Any = None,
    _ops: Any = None,
    _stringify: Any = None,
    _check_size: Any = None,
    _step: Any = None,
) -> Any:
    """Encode *value*, of the type the call's codec describes, as JSON."""
    shape, types = _geno_json_codec("json_encode", shape, types)
    ops = _GENO_JSON_OPS if _ops is None else _ops
    reserve = _geno_json_reserve("json_encode", _check_size, _step)
    node = _geno_json_to(value, shape, types, 0, ops, reserve)
    if _stringify is None:
        return json_stringify(node, _keep_last=True)
    return _stringify(node)


def json_encode_pretty(
    value: Any,
    indent: Any,
    shape: Any = None,
    types: Any = None,
    _ops: Any = None,
    _stringify: Any = None,
    _check_size: Any = None,
    _step: Any = None,
) -> Any:
    """Encode as json_encode does, indented as json_stringify_pretty indents."""
    shape, types = _geno_json_codec("json_encode_pretty", shape, types)
    ops = _GENO_JSON_OPS if _ops is None else _ops
    reserve = _geno_json_reserve("json_encode_pretty", _check_size, _step)
    node = _geno_json_to(value, shape, types, 0, ops, reserve)
    if _stringify is None:
        return json_stringify_pretty(node, indent, _keep_last=True)
    return _stringify(node, indent)


# Extern functions (proposal 0025). An extern's arguments become host values
# and its result is checked against its declared type, both by the shape the
# checker gives it (``geno/extern.py``). The interpreter shares this code
# through its own ``ops`` (``geno/typed_json.py``'s value adapter).


class _GenoExternFailure(Exception):
    """An extern call failed; the message is the panic's."""


class _GenoExternMismatch(Exception):
    """A host value does not have the form its Geno type requires."""


class _GenoExternLimit(Exception):
    """A resource limit hit while checking an extern's host result."""


_GENO_EXTERN_MAX_DEPTH = 320
# Loaded bindings by (module, attribute path); a module is imported once.
_GENO_EXTERN_HOSTS: dict = {}


def _geno_extern_ref_name(key: str) -> str:
    """Human-readable name for a codec user-type key (``.User`` -> ``User``)."""
    out = key[1:] if key.startswith(".") else key
    return out.replace("[.", "[").replace(", .", ", ").replace("(.", "(")


def _geno_extern_type_text(shape: Any) -> str:
    """The Geno type a shape describes, for messages."""
    kind = shape[0]
    simple = {
        "int": "Int",
        "float": "Float",
        "string": "String",
        "bool": "Bool",
        "unit": "Unit",
        "json": "JsonValue",
    }
    if kind in simple:
        return simple[kind]
    if kind == "list":
        return "List[" + _geno_extern_type_text(shape[1]) + "]"
    if kind == "option":
        return "Option[" + _geno_extern_type_text(shape[1]) + "]"
    if kind == "map":
        return "Map[String, " + _geno_extern_type_text(shape[1]) + "]"
    if kind == "ref":
        return _geno_extern_ref_name(shape[1])
    if kind == "extern_result":
        return "Result[" + _geno_extern_type_text(shape[1]) + ", String]"
    return "(" + ", ".join(_geno_extern_type_text(item) for item in shape[1]) + ")"


def _geno_extern_types(types: Any) -> dict[Any, Any]:
    return dict(types) if types else {}


def _geno_extern_mismatch(path: Any, wanted: str, value: Any) -> Any:
    where = "" if path is None else _geno_json_path(path) + ": "
    raise _GenoExternMismatch(
        where + "expected " + wanted + ", got " + type(value).__name__
    )


def _geno_extern_to_host(
    value: Any, shape: Any, ops: Any, types: Any = None, depth: int = 0
) -> Any:
    """The host value an argument of the type *shape* describes becomes."""
    kind = shape[0]
    if kind == "json":
        return _geno_extern_json_to_host(value, ops, depth)
    if depth >= _GENO_EXTERN_MAX_DEPTH:
        raise _GenoExternFailure(
            "an argument nested more than "
            + str(_GENO_EXTERN_MAX_DEPTH)
            + " levels deep"
        )
    if kind in ("int", "float", "string", "bytes", "bool"):
        return value
    if kind == "unit":
        return None
    if kind == "list":
        return [
            _geno_extern_to_host(item, shape[1], ops, types, depth + 1)
            for item in value
        ]
    if kind == "tuple":
        return tuple(
            _geno_extern_to_host(item, item_shape, ops, types, depth + 1)
            for item, item_shape in _builtin_zip(value, shape[1])
        )
    if kind == "option":
        if ops.is_variant(value, "Some"):
            return _geno_extern_to_host(
                ops.get(value, "value"), shape[1], ops, types, depth
            )
        return None
    if kind == "map":
        return {
            key: _geno_extern_to_host(item, shape[1], ops, types, depth + 1)
            for key, item in ops.map_pairs(value)
        }
    described = types[shape[1]]
    if described[0] == "enum":
        for constructor in described[1]:
            if ops.is_variant(value, constructor, shape[2]):
                return constructor
        raise _GenoExternFailure("a value that is not of its declared type")
    if described[0] == "record":
        return {
            name: _geno_extern_to_host(
                ops.get(value, name), field_shape, ops, types, depth + 1
            )
            for name, field_shape in described[2]
        }
    for constructor, fields in described[1]:
        if ops.is_variant(value, constructor, shape[2]):
            out: dict[str, Any] = {"type": constructor}
            for name, field_shape in fields:
                out[name] = _geno_extern_to_host(
                    ops.get(value, name), field_shape, ops, types, depth + 1
                )
            return out
    raise _GenoExternFailure("a value that is not of its declared type")


def _geno_extern_json_to_host(node: Any, ops: Any, depth: int) -> Any:
    if depth >= _GENO_EXTERN_MAX_DEPTH:
        # _geno_extern_prepare names the extern in front of this.
        raise _GenoExternFailure(
            "a JsonValue argument nested more than "
            + str(_GENO_EXTERN_MAX_DEPTH)
            + " levels deep"
        )
    tag = ops.tag(node)
    if tag == "JsonNull":
        return None
    if tag == "JsonArray":
        return [
            _geno_extern_json_to_host(item, ops, depth + 1)
            for item in ops.get(node, "items")
        ]
    if tag == "JsonObject":
        return {
            key: _geno_extern_json_to_host(item, ops, depth + 1)
            for key, item in ops.get(node, "entries")
        }
    return ops.get(node, "value")


def _geno_extern_dict_pairs(value: Any, path: Any, ops: Any) -> list[tuple[str, Any]]:
    """Validate and copy a host dict's string keys without running subclass hooks."""
    if not isinstance(value, dict):
        _geno_extern_mismatch(path, "a dict", value)
    _geno_extern_size(ops, "Map", dict.__len__(value))
    pairs: list[tuple[str, Any]] = []
    for key, item in dict.items(value):
        if not isinstance(key, str):
            _geno_extern_mismatch(path, "a dict with str keys", key)
        _geno_extern_size(ops, "String", str.__len__(key))
        pairs.append((_geno_extern_str(key), item))
    return pairs


def _geno_extern_fields(
    entries: dict[str, Any],
    fields: Any,
    types: Any,
    path: Any,
    ops: Any,
    depth: int,
) -> list[Any]:
    values: list[Any] = []
    for name, field_shape in fields:
        if name in entries:
            values.append(
                _geno_extern_from_host(
                    entries[name],
                    field_shape,
                    (path, _geno_json_key(name)),
                    ops,
                    depth,
                    types,
                )
            )
        elif field_shape[0] == "option":
            values.append(ops.none())
        else:
            where = "" if path is None else _geno_json_path(path) + ": "
            raise _GenoExternMismatch(where + "missing field " + _geno_json_quote(name))
    return values


def _geno_extern_from_host(
    value: Any,
    shape: Any,
    path: Any,
    ops: Any,
    depth: int,
    types: Any = None,
) -> Any:
    """The Geno value of the type *shape* describes that host *value* is."""
    if depth >= _GENO_EXTERN_MAX_DEPTH:
        raise _GenoExternMismatch("the result is nested too deeply")
    depth += 1
    kind = shape[0]
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            _geno_extern_mismatch(path, "Int", value)
        return _geno_extern_int(value, ops)
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _geno_extern_mismatch(path, "Float", value)
        try:
            # The number a subclass holds, without running its own hooks.
            return (
                int.__float__(value)
                if isinstance(value, int)
                else float.__float__(value)
            )
        except OverflowError:
            raise _GenoExternMismatch(
                ("" if path is None else _geno_json_path(path) + ": ")
                + "expected Float, got an int out of its range"
            ) from None
    if kind == "string":
        if not isinstance(value, str):
            _geno_extern_mismatch(path, "String", value)
        _geno_extern_size(ops, "String", str.__len__(value))
        return _geno_extern_str(value)
    if kind == "bytes":
        value_type = type(value)
        if value_type is _GenoBytes:
            _geno_extern_size(ops, "Bytes", _GenoBytes.__len__(value))
            return value
        if value_type.__module__ == "builtins" and value_type.__name__ == "bytearray":
            _geno_extern_size(ops, "Bytes", len(value))
            return _GenoBytes(value)
        _geno_extern_mismatch(path, "Bytes", value)
    if kind == "bool":
        if not isinstance(value, bool):
            _geno_extern_mismatch(path, "Bool", value)
        return value
    if kind == "unit":
        if value is not None:
            _geno_extern_mismatch(path, "None", value)
        return ops.unit()
    if kind == "option":
        if value is None:
            return ops.none()
        return ops.some(
            _geno_extern_from_host(value, shape[1], path, ops, depth, types)
        )
    if kind == "list":
        if not isinstance(value, (list, tuple)):
            _geno_extern_mismatch(path, "a list", value)
        size, items = _geno_extern_seq(value)
        _geno_extern_size(ops, "List", size)
        return [
            _geno_extern_from_host(
                item, shape[1], (path, "[" + str(index) + "]"), ops, depth, types
            )
            for index, item in _builtin_enumerate(items)
        ]
    if kind == "tuple":
        if not isinstance(value, (list, tuple)):
            _geno_extern_mismatch(path, "a tuple", value)
        size, items = _geno_extern_seq(value)
        if size != len(shape[1]):
            raise _GenoExternMismatch(
                ("" if path is None else _geno_json_path(path) + ": ")
                + "expected a tuple of "
                + str(len(shape[1]))
                + " items, got "
                + str(size)
            )
        return tuple(
            _geno_extern_from_host(
                item,
                item_shape,
                (path, "[" + str(index) + "]"),
                ops,
                depth,
                types,
            )
            for index, (item, item_shape) in _builtin_enumerate(
                _builtin_zip(items, shape[1])
            )
        )
    if kind == "map":
        pairs = [
            (
                key,
                _geno_extern_from_host(
                    item, shape[1], (path, _geno_json_key(key)), ops, depth, types
                ),
            )
            for key, item in _geno_extern_dict_pairs(value, path, ops)
        ]
        return ops.map(pairs)
    if kind == "ref":
        described = types[shape[1]]
        if described[0] == "enum":
            if not isinstance(value, str):
                _geno_extern_mismatch(path, "String", value)
            _geno_extern_size(ops, "String", str.__len__(value))
            tag_name = _geno_extern_str(value)
            if tag_name not in described[1]:
                where = "" if path is None else _geno_json_path(path) + ": "
                raise _GenoExternMismatch(
                    where
                    + "expected "
                    + _geno_json_one_of(described[1])
                    + ", got "
                    + _geno_json_quote(tag_name)
                )
            return ops.make(shape[2], tag_name, (), [])
        entries = dict(_geno_extern_dict_pairs(value, path, ops))
        if described[0] == "record":
            return ops.make(
                shape[2],
                described[1],
                described[2],
                _geno_extern_fields(entries, described[2], types, path, ops, depth),
            )
        if "type" not in entries:
            where = "" if path is None else _geno_json_path(path) + ": "
            raise _GenoExternMismatch(where + 'missing field "type"')
        chosen = entries["type"]
        type_path = (path, ".type")
        if not isinstance(chosen, str):
            _geno_extern_mismatch(type_path, "String", chosen)
        _geno_extern_size(ops, "String", str.__len__(chosen))
        tag_name = _geno_extern_str(chosen)
        for constructor, fields in described[1]:
            if constructor == tag_name:
                return ops.make(
                    shape[2],
                    constructor,
                    fields,
                    _geno_extern_fields(entries, fields, types, path, ops, depth),
                )
        raise _GenoExternMismatch(
            _geno_json_path(type_path)
            + ": expected "
            + _geno_json_one_of([constructor for constructor, _ in described[1]])
            + ", got "
            + _geno_json_quote(tag_name)
        )
    return _geno_extern_json_from_host(value, path, ops, depth)


def _geno_extern_json_from_host(value: Any, path: Any, ops: Any, depth: int) -> Any:
    if depth >= _GENO_EXTERN_MAX_DEPTH:
        raise _GenoExternMismatch("the result is nested too deeply")
    if value is None:
        return ops.node("JsonNull")
    if isinstance(value, bool):
        return ops.node("JsonBool", value)
    if isinstance(value, int):
        return ops.node("JsonInt", _geno_extern_int(value, ops))
    if isinstance(value, float):
        return ops.node("JsonFloat", float.__float__(value))
    if isinstance(value, str):
        _geno_extern_size(ops, "String", str.__len__(value))
        return ops.node("JsonString", _geno_extern_str(value))
    if isinstance(value, (list, tuple)):
        size, items = _geno_extern_seq(value)
        _geno_extern_size(ops, "List", size)
        return ops.node(
            "JsonArray",
            [
                _geno_extern_json_from_host(
                    item, (path, "[" + str(index) + "]"), ops, depth + 1
                )
                for index, item in _builtin_enumerate(items)
            ],
        )
    if isinstance(value, dict):
        _geno_extern_size(ops, "Map", dict.__len__(value))
        entries = []
        for key, item in dict.items(value):
            if not isinstance(key, str):
                _geno_extern_mismatch(path, "a dict with str keys", key)
            _geno_extern_size(ops, "String", str.__len__(key))
            key = _geno_extern_str(key)
            entries.append(
                (
                    key,
                    _geno_extern_json_from_host(
                        item, (path, _geno_json_key(key)), ops, depth + 1
                    ),
                )
            )
        return ops.node("JsonObject", entries)
    return _geno_extern_mismatch(path, "a JSON value", value)


def _geno_extern_seq(value: Any) -> Any:
    """Length and base iterator of a host list or tuple, skipping subclass hooks."""
    if isinstance(value, list):
        return list.__len__(value), list.__iter__(value)
    return tuple.__len__(value), tuple.__iter__(value)


def _geno_extern_int(value: Any, ops: Any) -> Any:
    """A host int result as a Geno Int, within the integer size limit.

    A subclass (an ``IntEnum`` member, say) becomes the plain int it holds,
    so Geno's equality and display see the same value on every backend;
    ``int.__int__`` reads it without running any method the subclass
    overrides. Compiled Python's adapter applies the integer size limit
    here; the interpreter's checks the whole result against its own limits
    afterwards.
    """
    if type(value) is not int:
        value = int.__int__(value)
    check = getattr(ops, "extern_int", None)
    if check is not None:
        try:
            check(value)
        except RuntimeError as exc:
            raise _GenoExternLimit(exc) from None
    return value


def _geno_extern_str(value: Any) -> Any:
    """A host str result as a plain str.

    A subclass (a ``StrEnum`` or ``(str, Enum)`` member, or one with its own
    ``__eq__``) is copied character by character: joining a lone item that
    is not an exact str builds a new str from its characters without calling
    any method it overrides (``str()`` would call ``__str__``, which a
    ``(str, Enum)`` member overrides to return its name).
    """
    if type(value) is str:
        return value
    return "".join([value])


def _geno_extern_spec(binding: Any) -> str:
    """A Python binding as it is written, ``module:attribute``."""
    module, attributes = binding
    return str(module) + ":" + ".".join(attributes)


def _geno_extern_size(ops: Any, kind: str, size: int) -> None:
    """Apply compiled Python's collection limit to a host container.

    The interpreter's adapter has no such hook: it checks the whole result
    against its own configured limits afterwards.
    """
    check = getattr(ops, "extern_size", None)
    if check is not None:
        try:
            check(kind, size)
        except RuntimeError as exc:
            raise _GenoExternLimit(exc) from None


def _geno_extern_load(name: str, binding: Any) -> Any:
    """The host function a Python binding names, imported on first use.

    Importing runs host code, so anything may fail; the caller's one handler
    reports it as a failure to load.
    """
    module, attributes = binding
    cached = _GENO_EXTERN_HOSTS.get(binding)
    if cached is not None:
        return cached
    import importlib

    target = importlib.import_module(module)
    for attribute in attributes:
        target = getattr(target, attribute)
    if not callable(target):
        raise _GenoExternFailure(
            "Extern function '"
            + name
            + "' has a python binding '"
            + _geno_extern_spec(binding)
            + "' that is not callable"
        )
    _GENO_EXTERN_HOSTS[binding] = target
    return target


def _geno_host_cancelled(exc: Any) -> bool:
    """Whether *exc* is an asyncio.CancelledError that the host raised.

    It is no Exception. When the calling task is itself being cancelled, it is
    the canceller's and must pass; Python 3.10 cannot tell the two apart.
    """
    import asyncio

    if not isinstance(exc, asyncio.CancelledError):
        return False
    try:
        task = asyncio.current_task()
    except RuntimeError:  # no loop runs: a synchronous extern
        return True
    cancelling = getattr(task, "cancelling", None)
    return cancelling is not None and not cancelling()


class _GenoExternBoundary:
    """Shared host-call error boundary for sync and async extern functions."""

    def __init__(self, name: str, binding: Any, result: Any, ops: Any) -> None:
        self.name = name
        self.binding = binding
        self.ops = ops
        self.fallible = result[0] == "extern_result"
        self.ok_shape = result[1] if self.fallible else result
        self.phase = "load"
        self.error_result: Any = None

    def __enter__(self) -> "_GenoExternBoundary":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc is None:
            return False
        if not isinstance(exc, Exception) and not _geno_host_cancelled(exc):
            return False
        if isinstance(exc, _GenoExternFailure):
            return False
        if isinstance(exc, _GenoExternMismatch):
            raise _GenoExternFailure(
                "Extern function '"
                + self.name
                + "' returned a value that is not "
                + _geno_extern_type_text(self.ok_shape)
                + ": "
                + str(exc)
            ) from None
        if isinstance(exc, _GenoExternLimit):
            raise exc.args[0] from None
        detail = type(exc).__name__ + ": " + str(exc)
        if self.phase == "load":
            raise _GenoExternFailure(
                "Extern function '"
                + self.name
                + "' could not load its python binding '"
                + _geno_extern_spec(self.binding)
                + "': "
                + detail
            ) from None
        if self.phase == "call" and self.fallible:
            try:
                _geno_extern_size(self.ops, "String", len(detail))
            except _GenoExternLimit as limit:
                raise limit.args[0] from None
            self.error_result = self.ops.err(detail)
            return True
        raise _GenoExternFailure(
            "Extern function '" + self.name + "' failed: " + detail
        ) from None


def _geno_extern_prepare(
    name: str, binding: Any, args: Any, params: Any, ops: Any, type_map: Any
) -> list[Any]:
    if binding is None:
        raise _GenoExternFailure(
            "Extern function '"
            + name
            + "' has no python binding, so it cannot run on this backend"
        )
    try:
        return [
            _geno_extern_to_host(value, shape, ops, type_map, 0)
            for value, shape in _builtin_zip(args, params)
        ]
    except _GenoExternFailure as failure:
        raise _GenoExternFailure(
            "Extern function '" + name + "' got " + str(failure)
        ) from None


def _geno_is_awaitable(value: Any) -> bool:
    import inspect

    return inspect.isawaitable(value)


def _geno_extern_invoke(
    name: str,
    binding: Any,
    args: Any,
    params: Any,
    result: Any,
    ops: Any,
    types: Any = None,
) -> Any:
    """Call extern *name* once its capability is granted.

    Raises ``_GenoExternFailure`` with the panic's message.
    """
    type_map = _geno_extern_types(types)
    host_args = _geno_extern_prepare(name, binding, args, params, ops, type_map)
    boundary = _GenoExternBoundary(name, binding, result, ops)
    with boundary:
        host = _geno_extern_load(name, binding)
        boundary.phase = "call"
        value = host(*host_args)
        boundary.phase = "convert"
        converted = _geno_extern_from_host(
            value, boundary.ok_shape, None, ops, 0, type_map
        )
        return ops.ok(converted) if boundary.fallible else converted
    return boundary.error_result


async def _geno_extern_invoke_async(
    name: str,
    binding: Any,
    args: Any,
    params: Any,
    result: Any,
    ops: Any,
    types: Any = None,
) -> Any:
    """Call async extern *name* once its capability is granted."""
    type_map = _geno_extern_types(types)
    host_args = _geno_extern_prepare(name, binding, args, params, ops, type_map)
    boundary = _GenoExternBoundary(name, binding, result, ops)
    with boundary:
        host = _geno_extern_load(name, binding)
        boundary.phase = "call"
        value = host(*host_args)
        if _geno_is_awaitable(value):
            value = await value
        boundary.phase = "convert"
        converted = _geno_extern_from_host(
            value, boundary.ok_shape, None, ops, 0, type_map
        )
        return ops.ok(converted) if boundary.fallible else converted
    return boundary.error_result


def _geno_extern_call(
    name: str,
    binding: Any,
    args: Any,
    params: Any,
    result: Any,
    types: Any = None,
) -> Any:
    """An extern call in compiled Python: the capability, then the host."""
    _require_cap("ffi", name)
    try:
        return _geno_extern_invoke(
            name, binding, args, params, result, _GENO_JSON_OPS, types
        )
    except _GenoExternFailure as failure:
        raise _geno_panic_error(str(failure)) from None


async def _geno_extern_call_async(
    name: str,
    binding: Any,
    args: Any,
    params: Any,
    result: Any,
    types: Any = None,
) -> Any:
    """An async extern call in compiled Python: the capability, then the host."""
    _require_cap("ffi", name)
    try:
        return await _geno_extern_invoke_async(
            name, binding, args, params, result, _GENO_JSON_OPS, types
        )
    except _GenoExternFailure as failure:
        raise _geno_panic_error(str(failure)) from None


def _geno_json_key_text(key: Any) -> str:
    """The JSON object key for a Map key: its display text, unless a scalar."""
    if isinstance(key, (str, bool, int, float)):
        return _geno_scalar_text(key)
    return _geno_format(key)


def _geno_value_to_python(value):
    """Convert any Geno value to a Python object for JSON serialization."""
    return _geno_unwind(_geno_json_value_walk(value))


def _geno_json_value_walk(value: Any) -> Any:
    # JsonValue constructors
    if isinstance(
        value,
        (JsonNull, JsonBool, JsonInt, JsonFloat, JsonString, JsonArray, JsonObject),
    ):
        return (yield _json_value_walk(value, False))
    # Option: None/Some
    if isinstance(value, type(None_)):
        return None
    if isinstance(value, Some):
        return (yield _geno_json_value_walk(value.value))
    # Result: Ok/Err
    if isinstance(value, Ok):
        return (yield _geno_json_value_walk(value.value))
    if isinstance(value, Err):
        return {"error": (yield _geno_json_value_walk(value.error))}
    # Generic compiled ADTs are dataclasses that inherit Constructor.
    if isinstance(value, Constructor):
        result = {"_tag": type(value).__name__}
        for name in value.__dataclass_fields__:
            field_value = _object_getattribute(value, name)
            result[name] = (
                field_value
                if type(field_value) in (int, str, bool)
                else (yield _geno_json_value_walk(field_value))
            )
        return result
    # Runtime-only containers fall back to their Geno display representation.
    if isinstance(value, (_GenoArray, _GenoMutableMap, _GenoVec, _GenoSet, _GenoBytes)):
        return _geno_format(value)
    # Generic ADT with _tag
    if hasattr(value, "_tag"):
        result = {"_tag": value._tag}
        for name, item in vars(value).items():
            if name != "_tag":
                result[name] = yield _geno_json_value_walk(item)
        return result
    # Dict (Map)
    if isinstance(value, dict):
        entries = {}
        for key, item in value.items():
            # The key is written first, whatever its value does.
            text = _geno_json_key_text(key)
            entries[text] = (
                item
                if type(item) in (int, str, bool)
                else (yield _geno_json_value_walk(item))
            )
        return entries
    # List/tuple
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            items.append(
                item
                if type(item) in (int, str, bool)
                else (yield _geno_json_value_walk(item))
            )
        return items
    # Primitives
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RuntimeError("json_to_string: Float must be finite")
        return value
    if isinstance(value, (bool, int, str)):
        return value
    if value is None:
        return None
    return _geno_format(value)


def json_to_string(value) -> str:
    """Convert any Geno value to a JSON string."""
    _check_collection_size(value)
    obj = _geno_value_to_python(value)
    return _json_dumps_under_limit("json_to_string", obj)


# =============================================================================
# CSV/TOML Builtins
# =============================================================================


_CSV_UNQUOTED_RE = _re.compile(r"[^,\r\n]*")


def _csv_rows(text: str) -> Any:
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


def csv_parse(text: str) -> list:
    """Parse CSV text into a list of rows."""
    rows: list[list[str]] = []
    for row in _csv_rows(text):
        _check_collection_kind("List", len(rows) + 1)
        _check_collection_kind("List", len(row))
        for field in row:
            _check_string_result_size("csv_parse", len(field))
        rows.append(row)
    return rows


def _csv_header_row_to_map(headers: list[str], row: list[str]) -> dict[str, str]:
    checked_row: dict[str, str] = {}
    for index, key in enumerate(headers):
        _check_string_result_size("csv_parse_with_headers", len(key))
        value = row[index] if index < len(row) else ""
        _check_string_result_size("csv_parse_with_headers", len(value))
        if key not in checked_row:
            _check_collection_kind("Map", len(checked_row) + 1)
        checked_row[key] = value
    return checked_row


def csv_parse_with_headers(text: str) -> list:
    """Parse CSV with first row as headers, returning list of maps."""
    reader = _csv_rows(text)
    headers = next(reader, None)
    if headers is None:
        return []

    rows: list[dict[str, str]] = []
    for row in reader:
        _check_collection_kind("List", len(rows) + 1)
        rows.append(_csv_header_row_to_map(headers, row))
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


def toml_parse(text: str):
    """Parse a TOML string into a JsonValue."""
    try:
        import tomllib as _tomllib
    except ImportError:
        try:
            import tomli as _tomllib  # type: ignore[no-redef]
        except ImportError:
            return _check_collection_size(
                Err("TOML parsing not available (install tomli for Python <3.11)")
            )
    try:
        obj = _tomllib.loads(text)
        _require_toml_json_value(obj)
        converted = _python_to_json_value(obj)
    except ValueError as e:
        return _check_collection_size(Err(str(e)))
    except RecursionError:
        return _check_collection_size(Err("toml_parse: input nested too deeply"))
    return _check_collection_size(Ok(converted))


# =============================================================================
# Extended Collection Builtins
# =============================================================================


def zip(list1, list2):
    """Combine two lists pairwise into a list of tuples."""
    return _checked_pairs([(a, b) for a, b in _builtin_zip(list1, list2)])


def enumerate(lst):
    """Return a list of (index, element) tuples."""
    return _enumerated(lst)


def _enumerated(items: list) -> list:
    pairs = [(i, v) for i, v in _builtin_enumerate(items)]
    if pairs:
        _check_value_size(pairs[-1][0])
    return _checked_pairs(pairs)


def flat_map(lst, fn):
    """Map a function over a list and flatten the results."""
    result: list[Any] = []
    for item in lst:
        mapped = fn(item)
        if not isinstance(mapped, list):
            raise RuntimeError("flat_map: function must return a list")
        _check_collection_kind("List", len(result) + len(mapped))
        result.extend(mapped)
    return result


def string_trim(text):
    return text.strip()


def string_trim_start(text):
    return text.lstrip()


def string_trim_end(text):
    return text.rstrip()


def _validate_pad_fill(func_name, fill_char):
    if not isinstance(fill_char, str):
        raise RuntimeError(f"{func_name}: fill_char must be a string")
    if len(fill_char) != 1:
        raise RuntimeError(f"{func_name}: fill_char must be a single character")


def string_pad_left(text, width, fill_char):
    _validate_pad_fill("string_pad_left", fill_char)
    _check_string_result_size("string_pad_left", max(len(text), width))
    return text.rjust(width, fill_char)


def string_pad_right(text, width, fill_char):
    _validate_pad_fill("string_pad_right", fill_char)
    _check_string_result_size("string_pad_right", max(len(text), width))
    return text.ljust(width, fill_char)


def string_char_at(text, index):
    if index < 0 or index >= len(text):
        return ""
    return text[index]


_ASCII_WHITESPACE = " \t\n\r\f\v"
_ASCII_DIGITS = "0123456789"
_ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"


def _ascii_test(text: str, allowed: str) -> bool:
    return bool(text) and all(char in allowed for char in text)


def string_is_empty(text: str) -> bool:
    return text == ""


def string_reverse(text: str) -> str:
    return text[::-1]


def string_lines(text: str) -> list:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def string_words(text: str) -> list:
    spaced = "".join(" " if char in _ASCII_WHITESPACE else char for char in text)
    return [word for word in spaced.split(" ") if word]


def string_is_digit(text: str) -> bool:
    return _ascii_test(text, _ASCII_DIGITS)


def string_is_alpha(text: str) -> bool:
    return _ascii_test(text, _ASCII_UPPER + _ASCII_LOWER)


def string_is_alphanumeric(text: str) -> bool:
    return _ascii_test(text, _ASCII_UPPER + _ASCII_LOWER + _ASCII_DIGITS)


def string_is_whitespace(text: str) -> bool:
    return _ascii_test(text, _ASCII_WHITESPACE)


def string_is_upper(text: str) -> bool:
    return _ascii_test(text, _ASCII_UPPER)


def string_is_lower(text: str) -> bool:
    return _ascii_test(text, _ASCII_LOWER)


def string_index_of(text: str, sub: str) -> Any:
    index = text.find(sub)
    if index < 0:
        return None_
    return Some(_require_safe_js_int(index, "string_index_of result"))


def string_last_index_of(text: str, sub: str) -> Any:
    index = text.rfind(sub)
    if index < 0:
        return None_
    return Some(_require_safe_js_int(index, "string_last_index_of result"))


def string_repeat(text, count):
    if count < 0:
        raise RuntimeError("string_repeat: count must be non-negative")
    if len(text) * count > _MAX_COLLECTION_SIZE:
        raise RuntimeError("string_repeat: result would exceed collection size limit")
    return text * count


def string_substring(text, start, stop):
    _require_str("string_substring", text, "text")
    _require_int("string_substring", start, "start")
    _require_int("string_substring", stop, "stop")
    start = max(0, start)
    stop = min(len(text), stop)
    return text[start:stop]


def string_split(text, delimiter):
    _check_collection_kind("List", _split_result_count("string_split", text, delimiter))
    result = text.split(delimiter)
    return result


def string_join(parts, separator):
    return _join_strings_under_limit("string_join", parts, separator)


def string_replace(text, old, new):
    _check_string_result_size("string_replace", _replace_result_size(text, old, new))
    return text.replace(old, new)


def string_to_upper(text):
    result = text.upper()
    _check_string_result_size("string_to_upper", len(result))
    return result


def string_to_lower(text):
    result = text.lower()
    _check_string_result_size("string_to_lower", len(result))
    return result


def string_starts_with(text, prefix):
    return text.startswith(prefix)


def string_ends_with(text, suffix):
    return text.endswith(suffix)


def string_contains(text, substring):
    return substring in text


def string_split_once(text, delimiter):
    if delimiter == "":
        raise RuntimeError("string_split_once: delimiter cannot be empty")
    if delimiter in text:
        parts = text.split(delimiter, 1)
        _check_collection_kind("Tuple", 2)
        return Some((parts[0], parts[1]))
    return None_


def math_abs(x):
    return abs(x)


def math_min(a, b):
    return _widen_mixed(_builtin_min(a, b), a, b)


def math_max(a, b):
    return _widen_mixed(_builtin_max(a, b), a, b)


def math_clamp(value, lo, hi):
    return _builtin_max(lo, _builtin_min(hi, value))


def math_floor(x):
    return _require_safe_js_int(math.floor(x), "math_floor result")


def math_ceil(x):
    return _require_safe_js_int(math.ceil(x), "math_ceil result")


def math_round(x):
    base = math.floor(x)
    rounded = base + (1 if x - base >= 0.5 else 0)
    return _require_safe_js_int(rounded, "math_round result")


def math_sqrt(x):
    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_sqrt: expected number, got {type(x).__name__}")
    if x < 0:
        raise RuntimeError("math_sqrt: argument must be non-negative")
    return math.sqrt(x)


def math_log(x):
    if not isinstance(x, (int, float)):
        raise RuntimeError(f"math_log: expected number, got {type(x).__name__}")
    if x <= 0:
        raise RuntimeError("math_log: argument must be positive")
    return math.log(x)


def math_sin(x):
    if math.isinf(x):
        raise RuntimeError("math_sin: argument must be finite")
    return math.sin(x)


def math_cos(x):
    if math.isinf(x):
        raise RuntimeError("math_cos: argument must be finite")
    return math.cos(x)


def math_pi():
    return math.pi


def math_e():
    return math.e


def math_random_int(lo, hi):
    _require_cap("random", "math_random_int")

    lo = _require_safe_js_int(lo, "math_random_int lower bound")
    hi = _require_safe_js_int(hi, "math_random_int upper bound")
    if lo > hi:
        raise RuntimeError("math_random_int: lower bound must be <= upper bound")
    result = _runtime_random.randint(lo, hi)  # noqa: S311
    return _require_safe_js_int(result, "math_random_int result")


def math_random_float():
    _require_cap("random", "math_random_float")
    return _runtime_random.random()  # noqa: S311


# =============================================================================
# Result stdlib
# =============================================================================


def result_map(result, f):
    if isinstance(result, Ok):
        return Ok(f(result.value))
    return result


def result_map_err(result, f):
    if isinstance(result, Err):
        return Err(f(result.error))
    return result


def result_and_then(result, f):
    if isinstance(result, Ok):
        return f(result.value)
    return result


def result_unwrap_or(result, default):
    if isinstance(result, Ok):
        return result.value
    return default


def result_unwrap(result: Any) -> Any:
    if isinstance(result, Ok):
        return result.value
    raise RuntimeError(f"unwrap called on Err: {_geno_format(result.error)}")


def result_expect(result: Any, message: str) -> Any:
    if isinstance(result, Ok):
        return result.value
    raise _geno_panic_error(f"{message}: {_geno_format(result.error)}")


def result_is_ok(result):
    return isinstance(result, Ok)


def result_is_err(result):
    return isinstance(result, Err)


def result_to_option(result):
    if isinstance(result, Ok):
        return Some(result.value)
    return None_


# =============================================================================
# Option stdlib
# =============================================================================


def option_map(option, f):
    if isinstance(option, Some):
        return Some(f(option.value))
    return None_


def option_and_then(option, f):
    if isinstance(option, Some):
        return f(option.value)
    return None_


def option_unwrap_or(option, default):
    if isinstance(option, Some):
        return option.value
    return default


def option_expect(option: Any, message: str) -> Any:
    if isinstance(option, Some):
        return option.value
    raise _geno_panic_error(message)


def option_is_some(option):
    return isinstance(option, Some)


def option_is_none(option):
    return isinstance(option, _None)


def option_flatten(option):
    if isinstance(option, Some) and isinstance(option.value, (Some, _None)):
        return option.value
    return None_


def option_to_result(option, err):
    if isinstance(option, Some):
        return Ok(option.value)
    return Err(err)


# =============================================================================
# Path stdlib
# =============================================================================


def path_join(base, child):
    result = _runtime_posixpath.join(base, child)
    _check_string_result_size("path_join", len(result))
    return result


def path_parent(path):
    return _runtime_posixpath.dirname(path)


def path_filename(path):
    return _runtime_posixpath.basename(path)


def path_extension(path):
    _, ext = _runtime_posixpath.splitext(path)
    return ext


def path_is_absolute(path):
    return _runtime_posixpath.isabs(path) or (
        len(path) >= 3
        and path[0] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        and path[1:3] == ":/"
    )


# =============================================================================
# DateTime stdlib
# =============================================================================


def datetime_now():
    _require_cap("clock", "datetime_now")
    return _require_safe_js_int(int(_runtime_time.time()), "datetime_now result")


def datetime_format(timestamp, fmt):
    _require_cap("clock", "datetime_format")
    # Delegate to clock_format so the JS and Python compiled backends, plus
    # the interpreter, all honor the same narrow directive contract
    # (%Y %m %d %H %M %S %%).
    return clock_format(timestamp, fmt)


def datetime_parse(text, fmt):
    _require_cap("clock", "datetime_parse")
    result = clock_parse(text, fmt)
    if isinstance(result, Some):
        return Some(_require_safe_js_int(int(result.value), "datetime_parse result"))
    return None_


def datetime_elapsed(start, end_time):
    _require_cap("clock", "datetime_elapsed")
    return _check_int_bits(int(end_time) - int(start))


# =============================================================================
# Serve stdlib
# =============================================================================

_http_routes: list[tuple[str, str, Callable[..., Any]]] = []


def http_respond(status, headers, body):
    _require_cap("serve", "http_respond")
    return HttpResponse(status=status, body=body, headers=headers)


_HTTP_HEADER_NAME_RE = _re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_HTTP_HEADER_VALUE_RE = _re.compile(r"[\t\x20-\x7e\x80-\xff]*")


_HTTP_LISTEN_REQUEST_DEADLINE_SECONDS = 30.0
_HTTP_LISTEN_MAX_BODY_BYTES = 1_048_576
_HTTP_FORBIDDEN_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def _http_request_header_values(headers: Any, name: str) -> tuple[str, ...]:
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        return tuple(get_all(name) or ())
    items = getattr(headers, "items", None)
    if callable(items):
        normalized = name.casefold()
        return tuple(
            value
            for key, value in items()
            if isinstance(key, str) and key.casefold() == normalized
        )
    value = headers.get(name)
    return () if value is None else (value,)


def _validated_http_request_content_length(headers: Any) -> int:
    if _http_request_header_values(headers, "Transfer-Encoding"):
        raise ValueError("Transfer-Encoding is not supported")
    values = _http_request_header_values(headers, "Content-Length")
    if not values:
        return 0
    if len(values) != 1 or "," in values[0]:
        raise ValueError("Ambiguous Content-Length header")
    raw = values[0]
    if raw.startswith("-"):
        raise ValueError("Invalid Content-Length: must not be negative")
    if raw != "0" and (
        not raw
        or raw[0] not in "123456789"
        or any(character not in "0123456789" for character in raw[1:])
    ):
        raise ValueError("Invalid Content-Length header")
    limit_text = str(_HTTP_LISTEN_MAX_BODY_BYTES)
    if len(raw) > len(limit_text) or (len(raw) == len(limit_text) and raw > limit_text):
        raise OverflowError("Request body too large")
    length = int(raw)
    if length > _HTTP_LISTEN_MAX_BODY_BYTES:  # defensive if the limit changes
        raise OverflowError("Request body too large")
    return length


def _read_exact_http_request_body(reader: Any, length: int) -> bytes:
    body = reader.read(length)
    if not isinstance(body, bytes):
        raise ValueError("Invalid request body stream")
    if len(body) != length:
        raise ValueError("Incomplete request body")
    return body


def _validate_http_response_headers(headers: Any) -> list:
    """Reject header names/values that could inject extra response headers.

    Mirrors the interpreter serve path (geno/_serve.py): a handler that
    reflects a client-supplied value into a response header must not be able
    to smuggle CRLF and split the response.
    """
    if headers is None:
        return []
    validated = []
    for header in headers:
        try:
            name, value = header
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Invalid response header entry") from exc
        if not isinstance(name, str) or not _HTTP_HEADER_NAME_RE.fullmatch(name):
            raise RuntimeError(f"Invalid response header name: {name!r}")
        if not isinstance(value, str) or any(
            (ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value
        ):
            raise RuntimeError(f"Invalid response header value for {name!r}")
        try:
            value.encode("latin-1", errors="strict")
        except UnicodeEncodeError as exc:
            raise RuntimeError(f"Invalid response header value for {name!r}") from exc
        if name.casefold() in _HTTP_FORBIDDEN_RESPONSE_HEADERS:
            raise RuntimeError(f"Response header is managed by the server: {name!r}")
        validated.append((name, value))
    return validated


def _validate_http_response_status(status: Any, response_body: bytes) -> bool:
    """Validate final response status and return whether it forbids a body."""
    if (
        not isinstance(status, int)
        or isinstance(status, bool)
        or not 200 <= status <= 599
    ):
        raise RuntimeError("Invalid response status")
    bodyless = status in {204, 205, 304}
    if bodyless and response_body:
        raise RuntimeError(f"HTTP status {status} must not include a response body")
    return bodyless


def http_route(method, path, handler):
    _require_cap("serve", "http_route")
    # Bound the route registry like the interpreter path does, so a program
    # cannot register unbounded routes.
    _check_collection_kind("Route registry", len(_http_routes) + 1)
    _http_routes.append((method.upper(), path, handler))


def http_listen(port):
    _require_cap("serve", "http_listen")
    import socket
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    try:
        trace: Any = (_GENO_TRACE, _geno_trace_anchor)
    except NameError:  # a library without `main` carries no table
        trace = (None, None)

    def _plain(handler: Any, status: int, body: str) -> None:
        encoded = body.encode("utf-8", errors="replace")
        handler.send_response(status)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.send_header("Content-Length", str(len(encoded)))
        handler.send_header("Connection", "close")
        handler.close_connection = True
        handler.end_headers()
        if handler.command != "HEAD":
            handler.wfile.write(encoded)

    class Handler(BaseHTTPRequestHandler):
        # Per-connection socket read timeout (StreamRequestHandler applies this
        # to the accepted connection). Stops a slow/stuck client from wedging
        # the single-threaded server indefinitely.
        timeout = 30

        def setup(self) -> None:
            super().setup()
            self.request.settimeout(self.timeout)
            self._absolute_request_deadline = threading.Timer(
                _HTTP_LISTEN_REQUEST_DEADLINE_SECONDS,
                self._expire_request,
            )
            self._absolute_request_deadline.daemon = True
            self._absolute_request_deadline.start()

        def _expire_request(self) -> None:
            try:
                self.request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        def finish(self) -> None:
            try:
                super().finish()
            finally:
                deadline = getattr(self, "_absolute_request_deadline", None)
                if deadline is not None:
                    deadline.cancel()

        def handle(self) -> None:
            try:
                super().handle()
            except OSError:
                pass  # The client went away, which is no failure of the server.

        def _handle(self):
            host_values = self.headers.get_all("Host", failobj=[]) or []
            bound_port = int(cast(Any, self.server).server_port)
            allowed_hosts = {
                f"127.0.0.1:{bound_port}",
                f"localhost:{bound_port}",
            }
            if bound_port == 80:
                allowed_hosts.update({"127.0.0.1", "localhost"})
            if len(host_values) != 1 or host_values[0].casefold() not in allowed_hosts:
                _plain(self, 421, "Misdirected Request")
                return
            try:
                content_length = _validated_http_request_content_length(self.headers)
            except OverflowError as exc:
                _plain(self, 413, str(exc))
                return
            except ValueError as exc:
                _plain(self, 400, str(exc))
                return
            if content_length:
                # Invalid UTF-8 in the body must be a 400, not an uncaught
                # UnicodeDecodeError that drops the connection.
                try:
                    body = _read_exact_http_request_body(
                        self.rfile, content_length
                    ).decode("utf-8")
                except UnicodeDecodeError:
                    _plain(self, 400, "Request body must be valid UTF-8")
                    return
                except ValueError as exc:
                    _plain(self, 400, str(exc))
                    return
            else:
                body = ""
            path_parts = self.path.split("?", 1)
            path = path_parts[0]
            query = path_parts[1] if len(path_parts) > 1 else ""
            headers = [(k, v) for k, v in self.headers.items()]
            request = HttpRequest(
                method=self.command, path=path, query=query, headers=headers, body=body
            )
            try:
                _check_collection_size(request)
            except RuntimeError as exc:
                _plain(self, 413, str(exc))
                return
            for r_method, r_path, handler in _http_routes:
                if r_method == self.command and r_path == path:
                    # A handler exception (or malformed response) must not drop
                    # the connection or leak a traceback to the client; log it
                    # server-side and return a generic 500.
                    try:
                        try:
                            response = handler(request)
                        finally:
                            _geno_flush_output()
                        status = response.status
                        response_headers = _validate_http_response_headers(
                            response.headers
                        )
                        response_body = response.body.encode("utf-8")
                        bodyless = _validate_http_response_status(status, response_body)
                    except Exception as exc:
                        print(
                            "Unhandled error in serve handler for "
                            f"{self.command} {path}",
                            file=sys.stderr,
                        )
                        _geno_report_uncaught(exc, trace[0], trace[1], sys.stderr)
                        _plain(self, 500, "Internal Server Error")
                        return
                    self.send_response(status)
                    for hk, hv in response_headers:
                        self.send_header(hk, hv)
                    if not bodyless:
                        self.send_header("Content-Length", str(len(response_body)))
                    self.send_header("Connection", "close")
                    self.close_connection = True
                    self.end_headers()
                    if not bodyless and self.command != "HEAD":
                        self.wfile.write(response_body)
                    return
            _plain(self, 404, "Not Found")

        def do_GET(self):
            if self.request_version == "HTTP/0.9":
                # No version, so no headers to check either. Answer with a
                # status line, as http.server does for a malformed request.
                self.request_version = ""
                _plain(self, 400, "Request line has no HTTP version")
                return
            self._handle()

        def do_POST(self):
            self._handle()

        def do_PUT(self):
            self._handle()

        def do_DELETE(self):
            self._handle()

        def do_PATCH(self) -> None:
            self._handle()

        def do_OPTIONS(self) -> None:
            self._handle()

        def do_HEAD(self) -> None:
            self._handle()

        def send_error(self, code: int, message: Any = None, explain: Any = None):
            # http_route accepts any method. BaseHTTPRequestHandler reports one
            # without a do_METHOD as 501, and uses that status for nothing else.
            if code == 501:
                self._handle()
            else:
                super().send_error(code, message, explain)

        def log_message(self, format, *args):
            pass

    if not 0 <= port <= 65535:
        raise RuntimeError("http_listen: port must be between 0 and 65535")
    try:
        server = HTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise RuntimeError(f"http_listen: failed to bind port {port}: {exc}") from exc
    # Port 0 asks the system for a free one.
    _geno_write_output(
        f"Listening on http://127.0.0.1:{server.server_port}", flush=True
    )
    server.serve_forever()


def map_from_list(pairs):
    result: dict[Any, Any] = {}
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise RuntimeError(
                "map_from_list: each element must be a (key, value) pair"
            )
        if pair[0] not in result:
            _check_collection_kind("Map", len(result) + 1)
        result[pair[0]] = pair[1]
    return result


def _map_literal(pairs: list[tuple[Any, Any]]) -> dict[Any, Any]:
    """Build the Map a `{key: value, ...}` literal denotes.

    A separate name from `map_from_list`, which a program may redefine.
    """
    result: dict[Any, Any] = {}
    for key, value in pairs:
        if key not in result:
            _check_collection_kind("Map", len(result) + 1)
        result[key] = value
    return result


def map_merge(m1, m2):
    expected = len(m1)
    for key in m2:
        if key not in m1:
            expected += 1
    _check_collection_kind("Map", expected)
    result = dict(m1)
    result.update(m2)
    return result


def map_filter_map(m, pred):
    return {k: v for k, v in m.items() if pred(k, v)}


def map_map_values(m, f):
    return {k: f(v) for k, v in m.items()}


def map_entries(m):
    _check_collection_kind("List", len(m))
    return _checked_pairs([(k, v) for k, v in m.items()])


def map_from_entries(entries):
    result: dict[Any, Any] = {}
    for entry in entries:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise RuntimeError(
                "map_from_entries: each element must be a (key, value) pair"
            )
        if entry[0] not in result:
            _check_collection_kind("Map", len(result) + 1)
        result[entry[0]] = entry[1]
    return result


def list_zip(xs, ys):
    return _checked_pairs([(a, b) for a, b in _builtin_zip(xs, ys)])


def list_enumerate(xs):
    return _enumerated(xs)


def list_all(xs, pred):
    return all(pred(x) for x in xs)


def list_flatten(xss):
    result: list[Any] = []
    for xs in xss:
        _check_collection_kind("List", len(result) + len(xs))
        result.extend(xs)
    return result


def list_chunk(xs, n):
    if n <= 0:
        raise RuntimeError("list_chunk: chunk size must be positive")
    return [xs[i : i + n] for i in range(0, len(xs), n)]


def list_take(xs, n):
    return xs[: max(0, n)]


def list_drop(xs, n):
    return xs[max(0, n) :]


def list_get(xs: list[Any], index: int) -> Any:
    if -len(xs) <= index < len(xs):
        return Some(xs[index])
    return None_


def list_first(xs: list[Any]) -> Any:
    return Some(xs[0]) if xs else None_


def list_last(xs: list[Any]) -> Any:
    return Some(xs[-1]) if xs else None_


def list_find(xs, pred):
    for x in xs:
        if pred(x):
            return Some(x)
    return None_


def list_find_index(xs, pred):
    for i, x in _builtin_enumerate(xs):
        if pred(x):
            return _check_collection_size(Some(i))
    return None_


def list_any(xs, pred):
    return any(pred(x) for x in xs)


def list_fold_right(xs, init, f):
    acc = init
    for x in reversed(xs):
        acc = f(x, acc)
    return acc


def list_intersperse(xs, sep):
    if not xs:
        return []
    _check_collection_kind("List", len(xs) * 2 - 1)
    result = [xs[0]]
    for x in xs[1:]:
        result.append(sep)
        result.append(x)
    return result


def list_group_by(xs, key_fn):
    groups: list[tuple[Any, list[Any]]] = []
    for x in xs:
        k = key_fn(x)
        for existing_key, items in groups:
            if existing_key == k:
                items.append(x)
                break
        else:
            _check_collection_kind("Tuple", 2)
            groups.append((k, [x]))
    return groups


def list_length(xs):
    return _require_safe_js_int(len(xs), "list_length result")


def list_map(xs, transform):
    return map_(xs, transform)


def list_filter(xs, predicate):
    return [x for x in xs if predicate(x)]


def clamp(value, min_val, max_val):
    """Clamp a numeric value to a range."""
    result = _builtin_max(min_val, _builtin_min(max_val, value))
    return _widen_mixed(result, value, min_val, max_val)


# =============================================================================
# Capability Parsing (for standalone compiled output)
# =============================================================================


# The names --cap takes (geno/capabilities.py KNOWN_CAPABILITIES; a test pins it).
_GENO_CAPABILITY_NAMES = (
    "clock",
    "env",
    "ffi",
    "fs",
    "http",
    "print",
    "process",
    "random",
    "regex",
    "serve",
    "stdin",
)


def _geno_read_options(argv: list[str]) -> tuple[list[str], list[str]]:
    """The capability names a standalone program is given, and what it ignores.

    Everything after the ``--`` separator is untrusted program input (it is
    exactly what cli_args() returns), so it must never be able to grant a
    capability to its own host.
    """
    names: list[str] = []
    ignored: list[str] = []
    i = 1
    while i < len(argv) and argv[i] != "--":
        value = None
        if argv[i].startswith("--cap="):
            value = argv[i][len("--cap=") :]
        elif argv[i] == "--cap" and i + 1 < len(argv) and argv[i + 1] != "--":
            i += 1
            value = argv[i]
        if value is None:
            ignored.append(argv[i])
        else:
            names += [name.strip() for name in value.split(",") if name.strip()]
        i += 1
    return names, ignored


def _geno_parse_caps():
    """Parse --cap flags from sys.argv when running as standalone compiled output.

    Returns a set of granted capability names.  An empty set means no
    capabilities were granted — all capability-gated builtins will be denied.
    This ensures standalone compiled output defaults to deny-all, matching
    the interpreter's fail-closed behaviour.
    """
    try:
        import sys as _sys

        argv = _sys.argv
    except Exception:  # sandbox may block sys access
        return set()
    return set(_geno_read_options(argv)[0])


def _geno_check_arguments() -> bool:
    """Report the arguments a standalone program cannot use, before ``main``.

    False when the program must not run with them.
    """
    import sys

    if not _GENO_CAPS_FROM_ARGV:
        return True
    names, ignored = _geno_read_options(sys.argv)
    unknown = [name for name in names if name not in _GENO_CAPABILITY_NAMES]
    message = None
    if unknown:
        valid = ", ".join(_GENO_CAPABILITY_NAMES)
        message = f"Unknown capability '{unknown[0]}'. Valid capabilities: {valid}."
    elif "--cap" in ignored:
        message = "--cap needs a capability name, as in --cap print"
    if message is not None:
        sys.stderr.write(f"Error: {message}\n")
        return False
    if ignored:
        shown = ", ".join(f"'{argument}'" for argument in ignored)
        sys.stderr.write(
            f"Warning: ignored {shown}. The program's own arguments go after '--', "
            "and its only option is --cap NAME.\n"
        )
    return True


_GENO_CAPS: frozenset[str]
# Whether the grant came from this script's own ``--cap`` flags.  Only then is
# "pass --cap" advice true: hosts that inject ``_GENO_CAPS`` (the ``geno run``
# worker, embedded execution) decide grants some other way.
_GENO_CAPS_FROM_ARGV: bool
try:
    _GENO_CAPS = frozenset(_GENO_CAPS)
    _GENO_CAPS_FROM_ARGV = False
except NameError:
    _GENO_CAPS = frozenset(_geno_parse_caps())
    _GENO_CAPS_FROM_ARGV = True


def _require_cap(cap_name: str, builtin_name: str) -> None:
    """Raise if the capability is not granted."""
    if cap_name not in _GENO_CAPS:
        # Same wording as geno.capabilities.capability_denied_message.
        message = (
            f"Capability denied: '{builtin_name}' requires the '{cap_name}' capability"
        )
        if _GENO_CAPS_FROM_ARGV:
            message += f"; pass '--cap {cap_name}' to grant it"
        error: Any = RuntimeError(message)
        # Provenance for the process-sandbox worker: only this helper sets it,
        # so a program cannot forge a denial by panicking with the same text.
        # The type stays RuntimeError, as for every other runtime failure.
        error._geno_capability_denied = cap_name
        raise error


# Host access in the process-isolated ``geno run`` worker (proposal 0013). The
# worker injects a read-only table holding one trusted binding per granted
# capability that needs the host; generated program code cannot name it.
# Standalone output and other sandboxes have no table and keep their own host
# access, byte for byte. A gated builtin checks ``_require_cap`` first, then
# looks up its binding outside any ``try``: a missing binding is a second,
# independent gate that never turns into an ``Err``.
_GENO_HOST: Any
try:
    _GENO_HOST = _GENO_HOST
except NameError:
    _GENO_HOST = None


class _GenoHostUnavailable(RuntimeError):
    """Internal: the isolated worker bound no host access for this capability."""


def _geno_host_module(name: str) -> Any:
    """Return the isolated worker's binding for *name*; None when standalone."""
    if _GENO_HOST is None:
        return None
    binding = _GENO_HOST.get(name)
    if binding is None:
        raise _GenoHostUnavailable(f"host access for '{name}' is not bound in this run")
    return binding


def _geno_environ() -> Any:
    """The isolated run's filtered environment snapshot; None when standalone."""
    host = _geno_host_module("env")
    return None if host is None else host.environ


def _minimal_process_env():
    import os

    env = {}
    for key in (
        "PATH",
        "Path",
        "SystemRoot",
        "SYSTEMROOT",
        "WINDIR",
        "windir",
        "COMSPEC",
        "ComSpec",
        "PATHEXT",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _process_env():
    if "env" in _GENO_CAPS:
        return None
    return _minimal_process_env()


def _geno_env_truthy(name: str) -> bool:
    import os as _os

    return _os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _geno_env_list(name: str):
    import os as _os

    raw = _os.environ.get(name)
    if raw is None:
        return None
    return [item for item in raw.split(_os.pathsep) if item]


def _fs_cli_arg_roots():
    import os as _os
    import sys as _sys

    roots = []
    after_separator = False
    for arg in _sys.argv[1:]:
        if arg == "--":
            after_separator = True
            continue
        if not after_separator or not isinstance(arg, str) or "\x00" in arg:
            continue
        if _os.path.isabs(arg):
            candidate = _os.path.realpath(arg)
        elif _os.sep in arg or (_os.altsep and _os.altsep in arg):
            candidate = _os.path.realpath(_os.path.abspath(arg))
        else:
            continue
        roots.append(
            candidate if _os.path.isdir(candidate) else _os.path.dirname(candidate)
        )
    return roots


def _fs_policy_roots() -> list[str]:
    import os as _os

    if "GENO_FS_ROOTS" in _os.environ:
        roots = _geno_env_list("GENO_FS_ROOTS")
        if not roots:
            raise RuntimeError(
                "GENO_FS_ROOTS must contain at least one filesystem root"
            )
    else:
        roots = [_os.getcwd(), *_fs_cli_arg_roots()]
    return [_os.path.realpath(root) for root in roots]


def _fs_absolute_roots(roots: list[str]) -> list[str]:
    """The roots that absolute paths may use: an explicit setting always wins."""
    import os as _os

    if "GENO_FS_ALLOW_ABSOLUTE" in _os.environ:
        return roots if _geno_env_truthy("GENO_FS_ALLOW_ABSOLUTE") else []
    if "GENO_FS_ROOTS" in _os.environ:
        return []
    return [_os.path.realpath(root) for root in _fs_cli_arg_roots()]


def _is_under_root(path: str, root: str) -> bool:
    import os as _os

    try:
        return _os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def _resolve_fs_path(path: str, fn_name: str) -> str:
    import os as _os

    if not isinstance(path, str):
        raise RuntimeError(f"{fn_name}: path must be String")
    roots = _fs_policy_roots()
    if _os.path.isabs(path):
        resolved = _os.path.realpath(path)
        absolute_roots = _fs_absolute_roots(roots)
        if any(_is_under_root(resolved, root) for root in absolute_roots):
            return resolved
        if any(_is_under_root(resolved, root) for root in roots):
            raise RuntimeError(f"{fn_name}: absolute paths are not allowed")
        raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")

    for root in roots:
        resolved = _os.path.realpath(_os.path.join(root, path))
        if _is_under_root(resolved, root):
            return resolved
    raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")


def _resolve_fs_lstat_path(path: str, fn_name: str) -> str:
    """Resolve parent components while preserving the final path component."""
    import os as _os

    if not isinstance(path, str):
        raise RuntimeError(f"{fn_name}: path must be String")

    def resolve_parent(parent: str) -> str:
        absolute = parent
        drive, tail = _os.path.splitdrive(absolute)
        if _os.path.altsep:
            tail = tail.replace(_os.path.altsep, _os.path.sep)
        current = drive + _os.path.sep if tail.startswith(_os.path.sep) else drive
        for component in tail.split(_os.path.sep):
            if not component or component == ".":
                continue
            if component == "..":
                current = _os.path.dirname(current)
            else:
                current = _os.path.realpath(_os.path.join(current, component))
        return current

    def resolve_candidate(candidate: str) -> str:
        parent, name = _os.path.split(candidate)
        if not name:
            return resolve_parent(candidate)
        return _os.path.normpath(_os.path.join(resolve_parent(parent), name))

    roots = _fs_policy_roots()
    if _os.path.isabs(path):
        resolved = resolve_candidate(path)
        absolute_roots = _fs_absolute_roots(roots)
        if any(_is_under_root(resolved, root) for root in absolute_roots):
            return resolved
        if any(_is_under_root(resolved, root) for root in roots):
            raise RuntimeError(f"{fn_name}: absolute paths are not allowed")
        raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")

    for root in roots:
        resolved = resolve_candidate(_os.path.join(root, path))
        if _is_under_root(resolved, root):
            return resolved
    raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")


def _fs_writes_allowed() -> bool:
    return not _geno_env_truthy("GENO_FS_READ_ONLY")


class _GenoOutputLimitError(RuntimeError):
    """Internal: host output exceeded the configured collection limit."""


def _check_limited_text_size(fn_name: str, size: int, limit_error_type) -> None:
    try:
        _check_string_result_size(fn_name, size)
    except RuntimeError as exc:
        if limit_error_type is RuntimeError:
            raise
        raise limit_error_type(str(exc)) from exc


def _read_limited_utf8_stream(
    reader, fn_name: str, *, limit_error_type=RuntimeError
) -> str:
    decoder = _runtime_codecs.getincrementaldecoder("utf-8")(errors="replace")
    parts: list[str] = []
    total = 0
    while True:
        chunk = reader.read(8192)
        if not chunk:
            break
        text = decoder.decode(chunk)
        if not text:
            continue
        total += len(text)
        _check_limited_text_size(fn_name, total, limit_error_type)
        parts.append(text)
    tail = decoder.decode(b"", final=True)
    if tail:
        total += len(tail)
        _check_limited_text_size(fn_name, total, limit_error_type)
        parts.append(tail)
    return "".join(parts)


def _read_limited_text_stream(
    reader, fn_name: str, *, limit_error_type=RuntimeError
) -> str:
    parts: list[str] = []
    total = 0
    while True:
        text = reader.read(8192)
        if not text:
            break
        total += len(text)
        _check_limited_text_size(fn_name, total, limit_error_type)
        parts.append(text)
    return "".join(parts)


def _check_limited_bytes_size(fn_name: str, size: int, limit_error_type: Any) -> None:
    try:
        _check_collection_kind("Bytes", size)
    except RuntimeError as exc:
        if limit_error_type is RuntimeError:
            raise
        raise limit_error_type(f"{fn_name}: {exc}") from exc


def _read_limited_bytes_stream(
    reader: Any, fn_name: str, *, limit_error_type: Any = RuntimeError
) -> Any:
    parts: list[Any] = []
    total = 0
    while True:
        chunk = reader.read(8192)
        if not chunk:
            break
        total += len(chunk)
        _check_limited_bytes_size(fn_name, total, limit_error_type)
        parts.append(chunk)
    return b"".join(parts)


def _stream_limited_text_lines(reader: Any, callback: Any, fn_name: str) -> Any:
    limit = _MAX_COLLECTION_SIZE
    while True:
        try:
            raw_line = reader.readline(limit + 2)
        except UnicodeDecodeError as exc:
            if fn_name == "stdin_each_line":
                return Err(f"stdin is not valid UTF-8: {exc}")
            return Err(str(exc))
        except (OSError, RuntimeError, ValueError) as exc:
            return Err(str(exc))
        if not raw_line:
            break
        if raw_line.endswith("\r\n"):
            line = raw_line[:-2]
        elif raw_line.endswith("\n") or raw_line.endswith("\r"):
            line = raw_line[:-1]
        else:
            line = raw_line
        _check_collection_kind("String", len(line))
        outcome = callback(line)
        if isinstance(outcome, Ok):
            if outcome.value is False:
                break
        elif isinstance(outcome, Err):
            return outcome
        else:
            raise RuntimeError(f"{fn_name}: callback must return Result[Bool, String]")
    return Ok(None)


def _stream_limited_bytes_chunks(
    reader: Any, chunk_size: int, callback: Any, fn_name: str
) -> Any:
    while True:
        try:
            chunk = reader.read(chunk_size)
        except (OSError, RuntimeError, ValueError) as exc:
            return Err(str(exc))
        if not chunk:
            break
        _check_collection_kind("Bytes", len(chunk))
        outcome = callback(chunk)
        if isinstance(outcome, Ok):
            if outcome.value is False:
                break
        elif isinstance(outcome, Err):
            return outcome
        else:
            raise RuntimeError(f"{fn_name}: callback must return Result[Bool, String]")
    return Ok(None)


def _normalized_http_url(url: str, fn_name: str) -> str:
    """Check *url* and return it as it is requested: as Node's URL parser writes it.

    Surrounding blanks, line breaks and the fragment are dropped, dot segments
    are resolved, and characters a request line cannot carry are
    percent-encoded. ``%`` escapes stay as they are.
    """
    from urllib.parse import quote, urlsplit

    text = _re.sub(r"[\t\r\n]", "", url.strip(bytes(range(33)).decode()))
    text = text.split("#", 1)[0]
    scheme_match = _re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", text)
    scheme = scheme_match.group(1).lower() if scheme_match else ""
    if scheme not in ("http", "https"):
        raise RuntimeError(
            f"{fn_name}: scheme '{scheme}' is not allowed, only http and https"
        )
    target = _re.fullmatch(
        r"[/\\]{2}([^/\\?]+)([^?]*)(.*)", text[len(scheme) + 1 :], _re.DOTALL
    )
    if target is None:
        raise RuntimeError(f"{fn_name}: URL must include a hostname")
    authority, path, query = target.groups()
    if "@" in authority:
        raise RuntimeError(
            f"{fn_name}: URL must not include credentials, use an Authorization header"
        )
    # urllib decodes escapes in a host, which would undo the checks below; only
    # an IPv6 zone may have one.
    if _re.search(r"[\x00-\x20\x7f]|^(?!\[).*%", authority):
        raise RuntimeError(f"{fn_name}: invalid host in URL")
    parsed = urlsplit(f"{scheme}://{authority}")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise RuntimeError(f"{fn_name}: invalid port in URL") from exc
    if not parsed.hostname:
        raise RuntimeError(f"{fn_name}: URL must include a hostname")

    segments: list[str] = []
    dots = ""
    for segment in path.replace("\\", "/").split("/")[1:]:
        dots = segment.lower().replace("%2e", ".")
        if dots == "..":
            del segments[-1:]
        elif dots != ".":
            segments.append(segment)
    if dots in {".", ".."}:
        segments.append("")
    safe = "!$%&()*+,/:;=@[]^|"
    path = "/" + quote("/".join(segments), safe=safe + "'")
    return f"{scheme}://{authority}{path}{quote(query, safe=safe + '?`{}' + chr(92))}"


def _validate_http_target(url: str, fn_name: str) -> None:
    from urllib.parse import urlsplit

    parsed = urlsplit(_normalized_http_url(url, fn_name))
    if _geno_env_truthy("GENO_HTTP_ALLOW_PRIVATE"):
        return

    _resolve_validated_http_addresses(
        parsed.hostname or "",
        parsed.port or (443 if parsed.scheme == "https" else 80),
        fn_name,
    )


def _is_public_http_ipv4(address: Any) -> bool:
    import ipaddress as _ipaddress

    denied = (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
    return not any(address in _ipaddress.IPv4Network(network) for network in denied)


def _is_public_native_http_ipv6(address: Any) -> bool:
    import ipaddress as _ipaddress

    denied = (
        "::/128",
        "::1/128",
        "100::/64",
        "5f00::/16",
        "2001::/23",
        "2001:20::/28",
        "2001:30::/28",
        "2001:db8::/32",
        "3fff::/20",
        "fc00::/7",
        "fe80::/10",
        "fec0::/10",
        "ff00::/8",
    )
    return not any(address in _ipaddress.IPv6Network(network) for network in denied)


def _validate_http_address(host: str, fn_name: str) -> None:
    if _geno_env_truthy("GENO_HTTP_ALLOW_PRIVATE"):
        return
    import ipaddress as _ipaddress

    try:
        address = _ipaddress.ip_address(host)
    except ValueError as exc:
        raise RuntimeError(
            f"{fn_name}: cannot validate resolved host {host!r}"
        ) from exc

    embedded_ipv4: list[Any] = []
    if isinstance(address, _ipaddress.IPv6Address):
        local_nat64 = _ipaddress.IPv6Network("64:ff9b:1::/48")
        ipv4_translated = _ipaddress.IPv6Network("::ffff:0:0:0/96")
        well_known_nat64 = _ipaddress.IPv6Network("64:ff9b::/96")
        if address in local_nat64 or address.teredo is not None:
            raise RuntimeError(f"{fn_name}: non-public network targets are not allowed")
        if address.ipv4_mapped is not None:
            embedded_ipv4.append(address.ipv4_mapped)
        if address.packed[:12] == bytes(12):
            embedded_ipv4.append(_ipaddress.IPv4Address(address.packed[-4:]))
        if address.sixtofour is not None:
            embedded_ipv4.append(address.sixtofour)
        if address in well_known_nat64:
            embedded_ipv4.append(_ipaddress.IPv4Address(address.packed[-4:]))
        if address in ipv4_translated:
            embedded_ipv4.append(_ipaddress.IPv4Address(address.packed[-4:]))

    if embedded_ipv4:
        if any(not _is_public_http_ipv4(item) for item in embedded_ipv4):
            raise RuntimeError(f"{fn_name}: non-public network targets are not allowed")
        return

    if isinstance(address, _ipaddress.IPv4Address):
        public = _is_public_http_ipv4(address)
    else:
        public = _is_public_native_http_ipv6(address)
    if not public:
        raise RuntimeError(f"{fn_name}: non-public network targets are not allowed")


def _http_origin(url: str) -> tuple[str, str, int | None]:
    from urllib.parse import urlparse as _urlparse

    parsed = _urlparse(url)
    scheme = parsed.scheme.lower()
    default_port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return (
        scheme,
        (parsed.hostname or "").lower().rstrip("."),
        parsed.port or default_port,
    )


def _strip_cross_origin_redirect_headers(
    source_url: str, target_url: str, redirected_request: Any
) -> None:
    if _http_origin(source_url) == _http_origin(target_url):
        return
    redirected_request.headers.clear()
    redirected_request.unredirected_hdrs.clear()


def _resolve_validated_http_addresses(
    hostname: str,
    port: int,
    fn_name: str,
) -> list[Any]:
    import socket as _socket

    try:
        infos = _socket.getaddrinfo(hostname, port, type=_socket.SOCK_STREAM)
    except OSError as exc:
        raise RuntimeError(f"{fn_name}: cannot resolve host {hostname!r}") from exc
    for info in infos:
        resolved_host = info[4][0]
        if not isinstance(resolved_host, str):
            raise RuntimeError(f"{fn_name}: cannot validate resolved host")
        _validate_http_address(resolved_host, fn_name)
    return infos


def _create_validated_http_connection(
    hostname: str,
    port: int,
    timeout: Any,
    source_address: Any,
    fn_name: str,
) -> Any:
    import socket as _socket

    infos = _resolve_validated_http_addresses(hostname, port, fn_name)
    last_error = None
    global_default_timeout = getattr(_socket, "_GLOBAL_DEFAULT_TIMEOUT", _GENO_MISSING)
    for family, socktype, proto, _canonname, sockaddr in infos:
        sock = _socket.socket(family, socktype, proto)
        try:
            if timeout is not global_default_timeout:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    if last_error is not None:
        raise last_error
    raise OSError(f"{fn_name}: cannot resolve host {hostname!r}")


def _process_pipe_chunk(stream: Any) -> "bytes | None":
    """Read ready bytes without blocking on a child that retains a pipe."""
    import os as _os

    if _os.name == "nt":
        import ctypes as _ctypes
        import msvcrt as _msvcrt
        from ctypes import wintypes as _wintypes

        kernel = cast(Any, _ctypes).WinDLL("kernel32", use_last_error=True)
        peek = kernel.PeekNamedPipe
        peek.argtypes = [
            _wintypes.HANDLE,
            _wintypes.LPVOID,
            _wintypes.DWORD,
            _wintypes.LPDWORD,
            _wintypes.LPDWORD,
            _wintypes.LPDWORD,
        ]
        peek.restype = _wintypes.BOOL
        available = _wintypes.DWORD()
        if not peek(
            cast(Any, _msvcrt).get_osfhandle(stream.fileno()),
            None,
            0,
            None,
            _ctypes.byref(available),
            None,
        ):
            error = cast(Any, _ctypes).get_last_error()
            if error == 109:  # ERROR_BROKEN_PIPE: every writer closed its handle
                return b""
            raise cast(Any, _ctypes).WinError(error)
        if not available.value:
            return None
        return _os.read(stream.fileno(), min(8192, available.value))

    import select as _select

    poll_api = cast(Any, _select)  # Unix-only API absent from Windows type stubs.
    poller = poll_api.poll()
    poller.register(stream, poll_api.POLLIN | poll_api.POLLHUP | poll_api.POLLERR)
    if not poller.poll(0):
        return None
    return _os.read(stream.fileno(), 8192)


def _capture_process_output(
    argv: list[str],
    *,
    input_text: "str | None",
    env: Any,
    timeout: float,
    limit: int,
    limit_error: "type[Exception]",
) -> Any:
    """Capture bounded UTF-8 output; never spool child output to disk.

    Poll raw pipes so timeout/overflow cleanup cannot wait on reader threads
    or on descendants retaining pipe handles. Explicit input uses a bounded
    file, avoiding pipe backpressure while stdout and stderr are drained.
    """
    import contextlib as _contextlib
    import subprocess as _subprocess
    import tempfile as _tempfile
    import time as _time

    if input_text is not None and len(input_text) > limit:
        raise limit_error(
            f"process: String size exceeds limit ({len(input_text)} > {limit})"
        )
    deadline = _time.monotonic() + timeout
    with _contextlib.ExitStack() as cleanup:
        stdin_file = None
        if input_text is not None:
            stdin_file = cleanup.enter_context(_tempfile.TemporaryFile())
            stdin_file.write(input_text.encode("utf-8"))
            stdin_file.seek(0)
        _geno_flush_output()
        if _time.monotonic() >= deadline:
            raise _subprocess.TimeoutExpired(argv, timeout)
        process = _subprocess.Popen(  # noqa: S603 - validated executable/argv
            argv,
            stdin=stdin_file,
            stdout=_subprocess.PIPE,
            stderr=_subprocess.PIPE,
            env=env,
            bufsize=0,
        )
        streams = [process.stdout, process.stderr]
        decoders = [
            _runtime_codecs.getincrementaldecoder("utf-8")(errors="replace")
            for _ in streams
        ]
        parts: list[list[str]] = [[], []]
        sizes = [0, 0]
        active = {0, 1}
        try:
            while active:
                if _time.monotonic() >= deadline:
                    raise _subprocess.TimeoutExpired(argv, timeout)
                progressed = False
                for index in tuple(active):
                    chunk = _process_pipe_chunk(streams[index])
                    if chunk is None:
                        continue
                    progressed = True
                    text = decoders[index].decode(chunk, final=not chunk)
                    sizes[index] += len(text)
                    if sizes[index] > limit:
                        raise limit_error(
                            f"process: String size exceeds limit ({sizes[index]} > {limit})"
                        )
                    if text:
                        parts[index].append(text)
                    if not chunk:
                        active.remove(index)
                if not progressed:
                    _time.sleep(min(0.005, max(0.0, deadline - _time.monotonic())))
            process.wait(timeout=max(0.0, deadline - _time.monotonic()))
            return _subprocess.CompletedProcess(
                argv, process.returncode, "".join(parts[0]), "".join(parts[1])
            )
        finally:
            # Unbuffered handles close immediately, even if descendants keep
            # their write ends open. Kill/reap the command on every failure.
            try:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=1)
            finally:
                for stream in streams:
                    if stream is not None:
                        stream.close()


def _process_allowlist():
    import os as _os

    raw = _geno_env_list("GENO_PROCESS_EXECUTABLES")
    if raw is None:
        return None
    return {_os.path.realpath(path) for path in raw}


def _validate_process_argv(argv, fn_name: str, *, process_env):
    import os as _os
    import shutil as _shutil

    if not argv:
        return None, f"{fn_name}: command must not be empty"
    program = argv[0]
    if not isinstance(program, str):
        return None, f"{fn_name}: program must be String"
    allow_path_search = _geno_env_truthy("GENO_PROCESS_ALLOW_PATH_SEARCH")
    if not allow_path_search and not _os.path.isabs(program):
        return None, f"{fn_name}: executable must be an absolute path"

    resolved = program
    if _os.path.isabs(program):
        resolved = _os.path.realpath(program)
    elif allow_path_search:
        path_env = None if process_env is None else process_env.get("PATH")
        found = _shutil.which(program, path=path_env)
        if found is None:
            return None, f"{fn_name}: executable not found: {program}"
        resolved = _os.path.realpath(found)

    allowlist = _process_allowlist()
    if allowlist is not None and resolved not in allowlist:
        return None, f"{fn_name}: executable is not in the configured allowlist"
    return [resolved, *argv[1:]], None


def _run_limited_process(argv, *, input_text=None):
    env = _process_env()
    argv, err = _validate_process_argv(argv, "process", process_env=env)
    if err is not None:
        raise ValueError(err)
    return _capture_process_output(
        argv,
        input_text=input_text,
        env=env,
        timeout=30,
        limit=_MAX_COLLECTION_SIZE,
        limit_error=_GenoOutputLimitError,
    )


# =============================================================================
# Bytes Operations (always available, immutable binary data)
# =============================================================================

_HEX_RE = _re.compile(r"^[0-9a-fA-F]*$")
_BASE64_RE = _re.compile(
    r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$"
)
_B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_B64_DECODE: dict[str, int] = dict(_builtin_zip(_B64_ALPHABET, range(64)))


def _require_bytes(func_name: str, value: Any) -> Any:
    if not isinstance(value, _GenoBytes):
        raise RuntimeError(f"{func_name}: expected Bytes, got {type(value).__name__}")
    return value


def bytes_from_list(xs: list[Any]) -> Any:
    if not isinstance(xs, list):
        raise RuntimeError(f"bytes_from_list expects list, got {type(xs).__name__}")
    _check_collection_kind("Bytes", len(xs))
    out: list[int] = []
    for i, item in _builtin_enumerate(xs):
        if isinstance(item, bool) or not isinstance(item, int):
            return Err(f"bytes_from_list: element {i} must be Int")
        if item < 0 or item > 255:
            return Err(f"bytes_from_list: byte value {item} out of range 0..255")
        out.append(item)
    return Ok(_GenoBytes(out))


def bytes_to_list(data: Any) -> list[int]:
    raw = _require_bytes("bytes_to_list", data)
    _check_collection_kind("List", len(raw))
    return list(raw)


def bytes_from_utf8(text: Any) -> Any:
    _require_str("bytes_from_utf8", text, "text")
    _check_collection_kind("Bytes", len(text))
    _require_utf8_text("bytes_from_utf8", text)
    raw = text.encode("utf-8")
    _check_collection_kind("Bytes", len(raw))
    return raw


def bytes_to_utf8(data: Any) -> Any:
    raw = _require_bytes("bytes_to_utf8", data)
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        # Fixed text, not the host decoder's message: the `Err` is a value
        # the program can observe, so it must match the JavaScript backend.
        return Err("bytes_to_utf8: invalid UTF-8 encoding")
    _check_string_result_size("bytes_to_utf8", len(text))
    return Ok(text)


def bytes_from_hex(text: Any) -> Any:
    _require_str("bytes_from_hex", text, "text")
    if len(text) % 2 != 0:
        return Err("bytes_from_hex: hex string must have even length")
    if not _HEX_RE.fullmatch(text):
        return Err("bytes_from_hex: invalid hex character")
    _check_collection_kind("Bytes", len(text) // 2)
    return Ok(_GenoBytes.fromhex(text))


def bytes_to_hex(data: Any) -> str:
    raw = _require_bytes("bytes_to_hex", data)
    _check_string_result_size("bytes_to_hex", len(raw) * 2)
    return str(raw.hex())


def bytes_from_base64(text: Any) -> Any:
    _require_str("bytes_from_base64", text, "text")
    if not _BASE64_RE.fullmatch(text):
        return Err("bytes_from_base64: invalid base64 encoding")
    pad = 2 if text.endswith("==") else (1 if text.endswith("=") else 0)
    out_len = (len(text) // 4) * 3 - pad
    _check_collection_kind("Bytes", out_len)
    if not text:
        return Ok(b"")
    table = _B64_DECODE
    out: list[int] = []
    n = len(text)
    i = 0
    while i < n:
        c0 = table[text[i]]
        c1 = table[text[i + 1]]
        p2 = text[i + 2]
        p3 = text[i + 3]
        if p2 == "=":
            out.append(((c0 << 2) | (c1 >> 4)) & 255)
        elif p3 == "=":
            c2 = table[p2]
            out.append(((c0 << 2) | (c1 >> 4)) & 255)
            out.append((((c1 & 15) << 4) | (c2 >> 2)) & 255)
        else:
            c2 = table[p2]
            c3 = table[p3]
            out.append(((c0 << 2) | (c1 >> 4)) & 255)
            out.append((((c1 & 15) << 4) | (c2 >> 2)) & 255)
            out.append((((c2 & 3) << 6) | c3) & 255)
        i += 4
    return Ok(_GenoBytes(out))


def bytes_to_base64(data: Any) -> str:
    raw = _require_bytes("bytes_to_base64", data)
    n = len(raw)
    out_len = ((n + 2) // 3) * 4
    _check_string_result_size("bytes_to_base64", out_len)
    if n == 0:
        return ""
    alpha = _B64_ALPHABET
    parts: list[str] = []
    full = n - (n % 3)
    i = 0
    while i < full:
        v = (raw[i] << 16) | (raw[i + 1] << 8) | raw[i + 2]
        parts.append(
            alpha[(v >> 18) & 63]
            + alpha[(v >> 12) & 63]
            + alpha[(v >> 6) & 63]
            + alpha[v & 63]
        )
        i += 3
    rem = n - full
    if rem == 1:
        v = raw[full] << 16
        parts.append(alpha[(v >> 18) & 63] + alpha[(v >> 12) & 63] + "==")
    elif rem == 2:
        v = (raw[full] << 16) | (raw[full + 1] << 8)
        parts.append(
            alpha[(v >> 18) & 63] + alpha[(v >> 12) & 63] + alpha[(v >> 6) & 63] + "="
        )
    return "".join(parts)


def bytes_length(data: Any) -> int:
    return len(_require_bytes("bytes_length", data))


def bytes_slice(data: Any, start: Any, stop: Any) -> Any:
    raw = _require_bytes("bytes_slice", data)
    if isinstance(start, bool) or not isinstance(start, int):
        raise RuntimeError("bytes_slice: start must be an integer")
    if isinstance(stop, bool) or not isinstance(stop, int):
        raise RuntimeError("bytes_slice: stop must be an integer")
    return raw[start:stop]


def bytes_concat(left: Any, right: Any) -> Any:
    lhs = _require_bytes("bytes_concat", left)
    rhs = _require_bytes("bytes_concat", right)
    _check_collection_kind("Bytes", len(lhs) + len(rhs))
    return lhs + rhs


# =============================================================================
# File I/O Builtins (capability-gated: --cap fs)
# =============================================================================


def fs_read_text(path: str) -> Any:
    """Read a text file, returning Result[String, String]."""
    _require_cap("fs", "fs_read_text")
    host = _geno_host_module("fs")
    if host is not None:
        # Isolated `geno run`: the trusted facade checks the path and opens
        # the file; this bounded reader reads it.
        try:
            with host.open_text_reader(path, "fs_read_text") as f:
                result = _read_limited_text_stream(
                    f, "fs_read_text", limit_error_type=_GenoOutputLimitError
                )
        except _GenoOutputLimitError:
            raise
        except (OSError, RuntimeError, ValueError) as e:
            return Err(str(e))
        return Ok(result)
    try:
        path = _resolve_fs_path(path, "fs_read_text")
        with open(path, encoding="utf-8") as f:
            result = _read_limited_text_stream(
                f, "fs_read_text", limit_error_type=_GenoOutputLimitError
            )
    except _GenoOutputLimitError:
        raise
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    return Ok(result)


def fs_write_text(path: str, content: str) -> Any:
    """Write text to a file, returning Result[Unit, String]."""
    _require_cap("fs", "fs_write_text")
    host = _geno_host_module("fs")
    if host is not None:
        # Isolated `geno run`: read-only mode raises; the facade then checks
        # the path and both write limits before it opens the file.
        host.require_writable("fs_write_text")
        try:
            host.write_text(path, content, "fs_write_text")
        except (OSError, RuntimeError, ValueError) as e:
            return Err(str(e))
        return Ok(None)
    if not _fs_writes_allowed():
        raise RuntimeError("fs_write_text: filesystem writes are not allowed")
    import os as _os

    try:
        path = _resolve_fs_path(path, "fs_write_text")
        # Opening the file truncates it, so text UTF-8 cannot encode fails first.
        data = content.replace("\n", _os.linesep).encode("utf-8")
        with open(path, "wb") as f:
            f.write(data)
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    return Ok(None)


def fs_read_bytes(path: str) -> Any:
    """Read raw bytes from a file, returning Result[Bytes, String]."""
    _require_cap("fs", "fs_read_bytes")
    host = _geno_host_module("fs")
    if host is not None:
        try:
            with host.open_bytes_reader(path, "fs_read_bytes") as f:
                result = _read_limited_bytes_stream(
                    f, "fs_read_bytes", limit_error_type=_GenoOutputLimitError
                )
        except _GenoOutputLimitError:
            raise
        except (OSError, RuntimeError, ValueError) as e:
            return Err(str(e))
        return Ok(result)
    try:
        resolved = _resolve_fs_path(path, "fs_read_bytes")
        with open(resolved, "rb") as f:
            result = _read_limited_bytes_stream(
                f, "fs_read_bytes", limit_error_type=_GenoOutputLimitError
            )
    except _GenoOutputLimitError:
        raise
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    return Ok(result)


def fs_write_bytes(path: str, content: Any) -> Any:
    """Write raw bytes to a file, returning Result[Unit, String]."""
    _require_cap("fs", "fs_write_bytes")
    host = _geno_host_module("fs")
    if host is not None:
        host.require_writable("fs_write_bytes")
        try:
            host.write_bytes(path, content, "fs_write_bytes")
        except (OSError, RuntimeError, ValueError, TypeError) as e:
            return Err(str(e))
        return Ok(None)
    if not _fs_writes_allowed():
        raise RuntimeError("fs_write_bytes: filesystem writes are not allowed")
    if not isinstance(content, _GenoBytes):
        return Err("fs_write_bytes: content must be Bytes")
    try:
        resolved = _resolve_fs_path(path, "fs_write_bytes")
        with open(resolved, "wb") as f:
            f.write(content)
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    return Ok(None)


def fs_each_line(path: str, callback: Any) -> Any:
    """Stream lines of a UTF-8 file to callback, closing the file on exit."""
    _require_cap("fs", "fs_each_line")
    host = _geno_host_module("fs")
    if host is not None:
        try:
            f = host.open_text_reader(path, "fs_each_line")
        except (OSError, RuntimeError, ValueError) as e:
            return Err(str(e))
        with f:
            return _stream_limited_text_lines(f, callback, "fs_each_line")
    try:
        resolved = _resolve_fs_path(path, "fs_each_line")
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    try:
        with open(resolved, encoding="utf-8") as f:
            return _stream_limited_text_lines(f, callback, "fs_each_line")
    except OSError as e:
        return Err(str(e))


def fs_each_chunk(path: str, chunk_size: Any, callback: Any) -> Any:
    """Stream raw byte chunks of a file to callback, closing the file on exit."""
    _require_cap("fs", "fs_each_chunk")
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int):
        return Err("fs_each_chunk: chunk_size must be Int")
    if chunk_size <= 0:
        return Err("fs_each_chunk: chunk_size must be positive")
    _check_collection_kind("Bytes", chunk_size)
    host = _geno_host_module("fs")
    if host is not None:
        try:
            f = host.open_bytes_reader(path, "fs_each_chunk")
        except (OSError, RuntimeError, ValueError) as e:
            return Err(str(e))
        with f:
            return _stream_limited_bytes_chunks(
                f, chunk_size, callback, "fs_each_chunk"
            )
    try:
        resolved = _resolve_fs_path(path, "fs_each_chunk")
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    try:
        with open(resolved, "rb") as f:
            return _stream_limited_bytes_chunks(
                f, chunk_size, callback, "fs_each_chunk"
            )
    except OSError as e:
        return Err(str(e))


def fs_list_dir(path: str):
    """List directory entries, returning Result[List[String], String]."""
    _require_cap("fs", "fs_list_dir")
    host = _geno_host_module("fs")
    if host is not None:
        # Isolated `geno run`: the facade lists a directory inside the roots.
        try:
            entries = host.list_dir(path, "fs_list_dir")
        except (OSError, RuntimeError, ValueError) as e:
            return Err(str(e))
        return _check_collection_size(Ok(entries))
    import os

    try:
        path = _resolve_fs_path(path, "fs_list_dir")
        entries = sorted(os.listdir(path))
    except (OSError, RuntimeError, ValueError) as e:
        return Err(str(e))
    return _check_collection_size(Ok(entries))


def fs_exists(path: str) -> bool:
    """Check if a path exists."""
    _require_cap("fs", "fs_exists")
    host = _geno_host_module("fs")
    try:
        if host is not None:
            # Isolated `geno run`: a path outside the roots raises, as standalone.
            return bool(host.exists(path, "fs_exists"))
        import os.path

        path = _resolve_fs_path(path, "fs_exists")
        return os.path.exists(path)
    except ValueError:
        # No file has a name with a NUL or an unpaired surrogate in it.
        return False


def _file_metadata_from_stat(stat_result: Any, fn_name: str) -> FileMetadata:
    import stat as _stat

    mode = stat_result.st_mode
    kind: Constructor
    if _stat.S_ISREG(mode):
        kind = FileKindFile()
    elif _stat.S_ISDIR(mode):
        kind = FileKindDirectory()
    elif _stat.S_ISLNK(mode):
        kind = FileKindSymlink()
    else:
        kind = FileKindOther()
    size = _require_safe_js_int(stat_result.st_size, f"{fn_name} size")
    modified_ms = _require_safe_js_int(
        stat_result.st_mtime_ns // 1_000_000,
        f"{fn_name} modified_ms",
    )
    return FileMetadata(kind, size, modified_ms)


def _file_metadata_from_parts(
    kind_name: str, size: int, mtime_ns: int, fn_name: str
) -> FileMetadata:
    """``FileMetadata`` from the isolated facade's classified stat triple."""
    kind: Constructor
    if kind_name == "file":
        kind = FileKindFile()
    elif kind_name == "directory":
        kind = FileKindDirectory()
    elif kind_name == "symlink":
        kind = FileKindSymlink()
    else:
        kind = FileKindOther()
    size = _require_safe_js_int(size, f"{fn_name} size")
    modified_ms = _require_safe_js_int(mtime_ns // 1_000_000, f"{fn_name} modified_ms")
    return FileMetadata(kind, size, modified_ms)


def fs_metadata(path: str) -> Any:
    """Return metadata for a path, following the final symbolic link."""
    _require_cap("fs", "fs_metadata")
    host = _geno_host_module("fs")
    if host is not None:
        # Isolated `geno run`: the facade stats and classifies the path.
        try:
            kind_name, size, mtime_ns = host.metadata(path, "fs_metadata", follow=True)
        except (OSError, RuntimeError, ValueError) as exc:
            return Err(str(exc))
        return _check_collection_size(
            Ok(_file_metadata_from_parts(kind_name, size, mtime_ns, "fs_metadata"))
        )
    import os as _os

    try:
        resolved = _resolve_fs_path(path, "fs_metadata")
        stat_result = _os.stat(resolved)
    except (OSError, RuntimeError, ValueError) as exc:
        return Err(str(exc))
    return _check_collection_size(
        Ok(_file_metadata_from_stat(stat_result, "fs_metadata"))
    )


def fs_symlink_metadata(path: str) -> Any:
    """Return metadata without following the final symbolic link."""
    _require_cap("fs", "fs_symlink_metadata")
    host = _geno_host_module("fs")
    if host is not None:
        # Isolated `geno run`: the facade describes the link itself.
        try:
            kind_name, size, mtime_ns = host.metadata(
                path, "fs_symlink_metadata", follow=False
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return Err(str(exc))
        return _check_collection_size(
            Ok(
                _file_metadata_from_parts(
                    kind_name, size, mtime_ns, "fs_symlink_metadata"
                )
            )
        )
    import os as _os

    try:
        resolved = _resolve_fs_lstat_path(path, "fs_symlink_metadata")
        stat_result = _os.lstat(resolved)
    except (OSError, RuntimeError, ValueError) as exc:
        return Err(str(exc))
    return _check_collection_size(
        Ok(_file_metadata_from_stat(stat_result, "fs_symlink_metadata"))
    )


def fs_canonicalize(path: str) -> Any:
    """Return the absolute, symlink-resolved path using portable separators."""
    _require_cap("fs", "fs_canonicalize")
    host = _geno_host_module("fs")
    if host is not None:
        # Isolated `geno run`: the facade resolves an existing path.
        try:
            resolved = host.canonicalize(path, "fs_canonicalize")
        except (OSError, RuntimeError, ValueError) as exc:
            return Err(str(exc))
        canonical = resolved.replace("\\", "/")
        _check_string_result_size("fs_canonicalize", len(canonical))
        return _check_collection_size(Ok(canonical))
    import os as _os

    try:
        resolved = _resolve_fs_path(path, "fs_canonicalize")
        if not _os.path.exists(resolved):
            raise FileNotFoundError(f"fs_canonicalize: path does not exist: {path}")
    except (OSError, RuntimeError, ValueError) as exc:
        return Err(str(exc))
    canonical = resolved.replace("\\", "/")
    _check_string_result_size("fs_canonicalize", len(canonical))
    return _check_collection_size(Ok(canonical))


# =============================================================================
# HTTP Builtins (capability-gated: --cap http)
# =============================================================================


def _validate_http_scheme(url: str, fn_name: str) -> None:
    _validate_http_target(url, fn_name)


def _checked_http_request_parts(
    method: str, headers: Any, fn_name: str
) -> list[tuple[str, str]]:
    """The header pairs, unless one or the method would malform the request."""
    if not _HTTP_HEADER_NAME_RE.fullmatch(method):
        raise ValueError(f"{fn_name}: invalid HTTP method '{method}'")
    if method == "CONNECT":
        raise ValueError(f"{fn_name}: HTTP method 'CONNECT' is not supported")
    pairs = []
    for name, value in headers:
        if not _HTTP_HEADER_NAME_RE.fullmatch(name):
            raise ValueError(f"{fn_name}: invalid header name '{name}'")
        if not _HTTP_HEADER_VALUE_RE.fullmatch(value):
            raise ValueError(f"{fn_name}: invalid value for header '{name}'")
        pairs.append((name, value))
    return pairs


def _write_http_request(
    connection: Any,
    method: str,
    target: str,
    headers: list[tuple[str, str]],
    data: "bytes | None",
) -> None:
    """Write one request with exactly the caller's header pairs, in order.

    urllib keeps one value per name and adds a form ``Content-Type``.
    """
    import sys

    given = {name.lower(): value.lower() for name, value in headers}
    connection.putrequest(
        method,
        target,
        skip_host="host" in given,
        skip_accept_encoding="accept-encoding" in given,
    )
    for name, value in headers:
        connection.putheader(name, value)
    if data is not None and not {"content-length", "transfer-encoding"} & set(given):
        connection.putheader("Content-Length", str(len(data)))
    if "user-agent" not in given:
        version = f"{sys.version_info[0]}.{sys.version_info[1]}"
        connection.putheader("User-Agent", f"Python-urllib/{version}")
    if "connection" not in given:
        connection.putheader("Connection", "close")
    connection.endheaders(
        data, encode_chunked="chunked" in given.get("transfer-encoding", "")
    )


class _HttpHeadLines:
    """The stream of a response while ``http.client`` reads its head.

    ``http.client`` drops every header after a line it cannot parse and takes a
    bare CR for a line end, which can lose the length of the body.
    """

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self._line_number = 0

    def close(self) -> None:
        self.stream.close()

    def readline(self, limit: int) -> bytes:
        from http.client import HTTPException

        line = cast(bytes, self.stream.readline(limit))
        self._line_number += 1
        if len(line) == limit or (not line and self._line_number == 1):
            return line  # http.client refuses both.
        if not line.endswith(b"\n"):
            raise HTTPException("incomplete headers")
        text = line[:-1].removesuffix(b"\r").decode("latin-1")
        valid = bool(_HTTP_HEADER_VALUE_RE.fullmatch(text))
        if self._line_number == 1:
            # http.client checks the fields of the status line, and Node lets the
            # reason phrase contain any character but a line end.
            valid = "\r" not in text
        elif not text:
            self._line_number = 0  # Another head follows an interim response.
        elif text[0] in " \t":
            valid = valid and self._line_number > 2  # Folds the line before it.
        else:
            name, colon, _ = text.partition(":")
            named = colon and _HTTP_HEADER_NAME_RE.fullmatch(name)
            valid = valid and bool(named)
        if not valid:
            raise HTTPException("malformed header line")
        return line


class _HttpResponseReader:
    """A received response whose read failures the builtins return as ``Err``.

    ``http.client`` raises its own exception type for a malformed body and
    reports a body shorter than its Content-Length as a normal end.
    """

    def __init__(self, response: Any, fn_name: str) -> None:
        self._response = response
        self._fn_name = fn_name
        self.status = response.status

    def getheaders(self) -> Any:
        return self._response.getheaders()

    def read(self, size: int = -1) -> bytes:
        from http.client import HTTPException

        try:
            chunk = cast(bytes, self._response.read(size))
        except HTTPException as exc:
            raise RuntimeError(f"{self._fn_name}: incomplete response body") from exc
        if not chunk and size and getattr(self._response, "length", None):
            raise RuntimeError(f"{self._fn_name}: incomplete response body")
        return chunk

    def __enter__(self) -> "_HttpResponseReader":
        self._response.__enter__()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self._response.__exit__(*exc_info)


def _http_client_request(
    method: str,
    url: str,
    headers: Any,
    data: "bytes | None",
    fn_name: str,
    redirect_count: int = 0,
) -> Any:
    """A urllib request carrying the header pairs ``_write_http_request`` sends."""
    from urllib.request import Request

    header_pairs = _checked_http_request_parts(method, headers, fn_name)
    target = _normalized_http_url(url, fn_name)
    req: Any = Request(target, data=data, method=method)  # noqa: S310
    req._geno_headers = header_pairs
    req._geno_redirect_count = redirect_count
    return req


def _open_http_url(request, *, timeout: int, fn_name: str):
    import http.client as _http_client
    import socket as _socket
    import ssl as _ssl
    import time as _time
    from urllib.parse import urljoin
    from urllib.request import (
        HTTPHandler,
        HTTPRedirectHandler,
        HTTPSHandler,
        ProxyHandler,
        build_opener,
    )

    class _FinalResponse(_http_client.HTTPResponse):
        """Skips interim (1xx) responses; ``http.client`` skips only 100."""

        def __init__(self, sock: Any, *args: Any, **kwargs: Any) -> None:
            super().__init__(sock, *args, **kwargs)
            self._interim_seconds = sock.gettimeout()

        def _read_status(self) -> Any:
            started = _time.monotonic()
            for _ in range(101):
                status_line = cast(Any, super())._read_status()
                if status_line[1] == 101 or status_line[1] >= 200:
                    return status_line
                _http_client.parse_headers(self.fp)
                # The socket timeout restarts with every read.
                if _time.monotonic() - started > self._interim_seconds:
                    # TimeoutError by another name: the sandbox withholds that one.
                    raise _socket.timeout("timed out")  # noqa: UP041
            raise RuntimeError(f"{fn_name}: too many interim responses")

        def begin(self) -> None:
            stream = self.fp
            self.fp: Any = _HttpHeadLines(stream)
            try:
                super().begin()
            finally:
                if self.fp is not None:  # http.client closed it otherwise.
                    self.fp = stream
            # http.client keeps the line breaks and trailing blanks of a value,
            # and reads past a Content-Length it cannot parse.
            fields = [
                (name, _re.sub(r"[ \t]*\r?\n[ \t]*", " ", value).strip(" \t"))
                for name, value in self.headers.items()
            ]
            lengths = {v for name, v in fields if name.lower() == "content-length"}
            if len(lengths) > 1 or not all(_re.fullmatch("[0-9]+", v) for v in lengths):
                raise _http_client.HTTPException("bad Content-Length header")
            for name, _ in fields:
                del self.headers[name]
            for name, value in fields:
                self.headers.add_header(name, value)
            # The last transfer coding frames the body. http.client compares the
            # whole value of the first header, and also expects chunks after a
            # status that never has a body.
            codings = ",".join(
                v for name, v in fields if v and name.lower() == "transfer-encoding"
            )
            last_coding = codings.rpartition(",")[2].strip(" \t").lower()
            bodyless = self.status in (101, 204, 304)
            self.chunked = last_coding == "chunked" and not bodyless
            if self.chunked:
                self.chunk_left = self.length = None

    class _ExactRequest:
        response_class: Any = _FinalResponse

        def __init__(self, *args: Any, header_pairs: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._header_pairs = header_pairs

        def request(
            self, method: str, url: str, body: Any = None, *_args: Any, **_kwargs: Any
        ) -> None:
            _write_http_request(self, method, url, self._header_pairs, body)

    class _ValidatedHTTPConnection(_ExactRequest, _http_client.HTTPConnection):
        def connect(self) -> None:
            self.sock = _create_validated_http_connection(
                self.host,
                self.port,
                self.timeout,
                getattr(self, "source_address", None),
                fn_name,
            )

    class _ValidatedHTTPSConnection(_ExactRequest, _http_client.HTTPSConnection):
        def connect(self) -> None:
            self.sock = _create_validated_http_connection(
                self.host,
                self.port,
                self.timeout,
                getattr(self, "source_address", None),
                fn_name,
            )
            context = getattr(self, "_context", None) or _ssl.create_default_context()
            self.sock = context.wrap_socket(
                self.sock,
                server_hostname=self.host,
            )

    class _ValidatedHTTPHandler(HTTPHandler):
        def http_request(self, request: Any) -> Any:
            return request  # urllib's own step only adds headers

        def http_open(self, request: Any) -> Any:
            return self.do_open(
                cast(Any, _ValidatedHTTPConnection),
                request,
                header_pairs=request._geno_headers,
            )

    class _ValidatedHTTPSHandler(HTTPSHandler):
        def https_request(self, request: Any) -> Any:
            return request

        def https_open(self, request: Any) -> Any:
            return self.do_open(
                cast(Any, _ValidatedHTTPSConnection),
                request,
                header_pairs=request._geno_headers,
            )

    class _HttpOnlyRedirectHandler(HTTPRedirectHandler):
        def http_error_302(
            self,
            request: Any,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
        ) -> Any:
            location = headers.get("Location")
            if not location:
                return None
            fp.close()
            redirect_count = request._geno_redirect_count + 1
            if redirect_count > 10:
                raise RuntimeError(f"{fn_name}: too many redirects")
            # http.client decodes header bytes as Latin-1.
            location = _re.sub(
                r"[\x80-\xff]", lambda match: f"%{ord(match[0]):02X}", location
            )
            target_url = urljoin(request.full_url, location)
            if _re.match(r"[^?#]*\?(#|$)", location):
                # urljoin ignores an empty query, which replaces the old one.
                target_url = _re.sub(r"(\?[^#]*)?(#.*)?$", r"?\2", target_url, count=1)
            _validate_http_scheme(target_url, fn_name)
            method = request.get_method()
            data = request.data
            header_pairs = request._geno_headers
            if _http_origin(request.full_url) != _http_origin(target_url):
                header_pairs = []
            if (code == 303 and method not in {"GET", "HEAD"}) or (
                code in {301, 302} and method == "POST"
            ):
                method, data = "GET", None
                header_pairs = [
                    (name, value)
                    for name, value in header_pairs
                    if name.lower()
                    not in {"content-length", "content-type", "transfer-encoding"}
                ]
            return self.parent.open(
                _http_client_request(
                    method, target_url, header_pairs, data, fn_name, redirect_count
                ),
                timeout=request.timeout,
            )

        # Python 3.10 does not register 308 as a redirect status.
        http_error_301 = http_error_303 = cast(Any, http_error_302)
        http_error_307 = http_error_308 = cast(Any, http_error_302)

    return build_opener(
        ProxyHandler({}),
        _ValidatedHTTPHandler,
        _ValidatedHTTPSHandler,
        _HttpOnlyRedirectHandler,
    ).open(request, timeout=timeout)


def _send_http_request(
    method: str, url: str, headers: Any, data: "bytes | None", fn_name: str
) -> Any:
    """Send one request; return its response, whatever its status."""
    from http.client import HTTPException
    from urllib.error import HTTPError

    _validate_http_scheme(url, fn_name)
    req = _http_client_request(method, url, headers, data, fn_name)
    _geno_flush_output()
    response: Any
    try:
        response = _open_http_url(req, timeout=30, fn_name=fn_name)
    except HTTPError as http_error:
        response = http_error
    except HTTPException as exc:
        reason = str(exc).strip()
        raise RuntimeError(f"{fn_name}: invalid HTTP response: {reason}") from exc
    return _HttpResponseReader(response, fn_name)


def _http_body(method: str, url: str, body: Any, fn_name: str) -> Any:
    """Send one request, returning Result[String, String] with the response body.

    Every received status is a response. Scheme, transport, redirect-policy
    and network-policy failures are ``Err``; exceeding the output limit is not.
    """
    host = _geno_host_module("http")
    if host is not None:
        # Isolated `geno run`: the trusted client validates, pins and sends.
        try:
            with host.open_body(method, url, body, fn_name) as resp:
                result = _read_limited_utf8_stream(
                    resp, fn_name, limit_error_type=_GenoOutputLimitError
                )
        except _GenoOutputLimitError:
            raise
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            return Err(str(e))
        _check_string_result_size(fn_name, len(result))
        return Ok(result)
    headers = [] if body is None else [("Content-Type", "application/json")]
    try:
        with _send_http_request(method, url, headers, body, fn_name) as resp:
            result = _read_limited_utf8_stream(
                resp, fn_name, limit_error_type=_GenoOutputLimitError
            )
    except _GenoOutputLimitError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        return Err(str(e))
    _check_string_result_size(fn_name, len(result))
    return Ok(result)


def http_fetch(url: str) -> Any:
    """GET a URL, returning Result[String, String] with the response body."""
    _require_cap("http", "http_fetch")
    return _http_body("GET", url, None, "http_fetch")


def http_fetch_bytes(url: str) -> Any:
    """GET a URL, returning Result[Bytes, String] with the raw response body."""
    _require_cap("http", "http_fetch_bytes")
    host = _geno_host_module("http")
    if host is not None:
        try:
            with host.open_body("GET", url, None, "http_fetch_bytes") as resp:
                result = _read_limited_bytes_stream(
                    resp, "http_fetch_bytes", limit_error_type=_GenoOutputLimitError
                )
        except _GenoOutputLimitError:
            raise
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            return Err(str(e))
        return Ok(result)
    try:
        with _send_http_request("GET", url, [], None, "http_fetch_bytes") as resp:
            result = _read_limited_bytes_stream(
                resp, "http_fetch_bytes", limit_error_type=_GenoOutputLimitError
            )
    except _GenoOutputLimitError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        return Err(str(e))
    return Ok(result)


def http_post(url: str, body: str) -> Any:
    """POST JSON to a URL, returning Result[String, String] with the body."""
    _require_cap("http", "http_post")
    try:
        data = body.encode("utf-8")
    except UnicodeEncodeError as e:
        return Err(str(e))
    return _http_body("POST", url, data, "http_post")


def http_request(method: str, url: str, headers, body):
    """Make an HTTP request, returning Result[HttpResponse, String]."""
    _require_cap("http", "http_request")
    host = _geno_host_module("http")
    if host is not None:
        # Isolated `geno run`: the trusted client validates, pins and sends.
        try:
            with host.open_request(method, url, headers, body, "http_request") as resp:
                resp_headers = [(k, v) for k, v in resp.getheaders()]
                body_text = _read_limited_utf8_stream(
                    resp, "http_request", limit_error_type=_GenoOutputLimitError
                )
                response = HttpResponse(resp.status, body_text, resp_headers)
        except _GenoOutputLimitError:
            raise
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            return Err(str(e))
        return _check_collection_size(Ok(response))
    try:
        normalized_method = method.upper()
        data = (
            None
            if normalized_method in {"GET", "HEAD"} and body == ""
            else body.encode("utf-8")
            if body is not None
            else None
        )
        with _send_http_request(
            normalized_method, url, headers, data, "http_request"
        ) as resp:
            resp_headers = [(k, v) for k, v in resp.getheaders()]
            body_text = _read_limited_utf8_stream(
                resp, "http_request", limit_error_type=_GenoOutputLimitError
            )
            response = HttpResponse(resp.status, body_text, resp_headers)
    except _GenoOutputLimitError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        return Err(str(e))
    return _check_collection_size(Ok(response))


# =============================================================================
# Process Execution Builtins (capability-gated)
# =============================================================================


def exec_(command: str):
    """Execute a command and return Result[ProcessResult, String]."""
    _require_cap("process", "exec")
    import shlex as _shlex
    import subprocess as _subprocess

    try:
        if not isinstance(command, str):
            return Err("exec: command must be String")
        result = _run_limited_process(_shlex.split(command))
    except _GenoOutputLimitError:
        raise
    except _subprocess.TimeoutExpired:
        return Err("Process timed out")
    except (
        OSError,
        ValueError,
        TypeError,
        UnicodeError,
        _subprocess.SubprocessError,
    ) as e:
        return Err(str(e))
    return _check_collection_size(
        Ok(ProcessResult(result.returncode, result.stdout, result.stderr))
    )


def exec_with_input(command: str, stdin: str):
    """Execute a command with stdin and return Result[ProcessResult, String]."""
    _require_cap("process", "exec_with_input")
    import shlex as _shlex
    import subprocess as _subprocess

    try:
        if not isinstance(command, str):
            return Err("exec_with_input: command must be String")
        if not isinstance(stdin, str):
            return Err("exec_with_input: stdin must be String")
        result = _run_limited_process(_shlex.split(command), input_text=stdin)
    except _GenoOutputLimitError:
        raise
    except _subprocess.TimeoutExpired:
        return Err("Process timed out")
    except (
        OSError,
        ValueError,
        TypeError,
        UnicodeError,
        _subprocess.SubprocessError,
    ) as e:
        return Err(str(e))
    return _check_collection_size(
        Ok(ProcessResult(result.returncode, result.stdout, result.stderr))
    )


def spawn(program, args):
    """Spawn a program with a typed argv list — no shell, no caller quoting."""
    _require_cap("process", "spawn")
    import subprocess as _subprocess

    if not isinstance(program, str):
        return Err(f"spawn: program must be String, got {type(program).__name__}")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return Err("spawn: args must be List[String]")
    try:
        result = _run_limited_process([program, *args])
    except _GenoOutputLimitError:
        raise
    except _subprocess.TimeoutExpired:
        return Err("Process timed out")
    except (
        OSError,
        ValueError,
        TypeError,
        UnicodeError,
        _subprocess.SubprocessError,
    ) as e:
        return Err(str(e))
    return _check_collection_size(
        Ok(ProcessResult(result.returncode, result.stdout, result.stderr))
    )


def spawn_with_input(program, args, stdin):
    """Spawn a program with argv list and stdin text."""
    _require_cap("process", "spawn_with_input")
    import subprocess as _subprocess

    if not isinstance(program, str):
        return Err(
            f"spawn_with_input: program must be String, got {type(program).__name__}"
        )
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return Err("spawn_with_input: args must be List[String]")
    if not isinstance(stdin, str):
        return Err(
            f"spawn_with_input: stdin must be String, got {type(stdin).__name__}"
        )
    try:
        result = _run_limited_process([program, *args], input_text=stdin)
    except _GenoOutputLimitError:
        raise
    except _subprocess.TimeoutExpired:
        return Err("Process timed out")
    except (
        OSError,
        ValueError,
        TypeError,
        UnicodeError,
        _subprocess.SubprocessError,
    ) as e:
        return Err(str(e))
    return _check_collection_size(
        Ok(ProcessResult(result.returncode, result.stdout, result.stderr))
    )


def stdin_read_all():
    """Read stdin to EOF as UTF-8. Non-UTF-8 input returns Err."""
    _require_cap("stdin", "stdin_read_all")
    host = _geno_host_module("stdin")
    if host is not None:
        # Isolated `geno run`: trusted code reads the program's input lazily,
        # chunk by chunk, against the collection limit.
        try:
            text = host.read_text(lambda size: _check_collection_kind("String", size))
        except OSError as e:
            return Err(str(e))
        except UnicodeError as e:
            return Err(f"stdin is not valid UTF-8: {e}")
        return _check_collection_size(Ok(text))
    import sys as _sys

    if _sys.stdin is None:
        return Err("stdin is not available")
    _geno_flush_output()
    try:
        buffered = getattr(_sys.stdin, "buffer", None)
        data = buffered.read() if buffered is not None else _sys.stdin.read()
    except OSError as e:
        return Err(str(e))
    except UnicodeDecodeError as e:
        return Err(f"stdin is not valid UTF-8: {e}")
    if isinstance(data, bytes):
        try:
            return _check_collection_size(Ok(data.decode("utf-8")))
        except UnicodeDecodeError as e:
            return Err(f"stdin is not valid UTF-8: {e}")
    if isinstance(data, str):
        return _check_collection_size(Ok(data))
    return Err(f"stdin returned unsupported type: {type(data).__name__}")


def _stream_limited_utf8_bytes_lines(reader: Any, callback: Any, fn_name: str) -> Any:
    limit = _MAX_COLLECTION_SIZE
    max_raw = limit * 4 + 2
    while True:
        try:
            raw_line = reader.readline(max_raw)
        except (OSError, RuntimeError, ValueError) as exc:
            return Err(str(exc))
        if not raw_line:
            break
        truncated = not raw_line.endswith(b"\n") and len(raw_line) == max_raw
        try:
            decoded, _ = _runtime_codecs.utf_8_decode(raw_line, "strict", not truncated)
        except UnicodeDecodeError as exc:
            if fn_name == "stdin_each_line":
                return Err(f"stdin is not valid UTF-8: {exc}")
            return Err(str(exc))
        if decoded.endswith("\r\n"):
            line = decoded[:-2]
        elif decoded.endswith("\n") or decoded.endswith("\r"):
            line = decoded[:-1]
        else:
            line = decoded
        _check_collection_kind("String", len(line))
        outcome = callback(line)
        if isinstance(outcome, Ok):
            if outcome.value is False:
                break
        elif isinstance(outcome, Err):
            return outcome
        else:
            raise RuntimeError(f"{fn_name}: callback must return Result[Bool, String]")
    return Ok(None)


def stdin_each_line(callback: Any) -> Any:
    """Stream UTF-8 lines from stdin to callback."""
    _require_cap("stdin", "stdin_each_line")
    host = _geno_host_module("stdin")
    if host is not None:
        while True:
            try:
                line = host.read_line(
                    lambda size: _check_collection_kind("String", size)
                )
            except OSError as e:
                return Err(str(e))
            except UnicodeError as e:
                return Err(f"stdin is not valid UTF-8: {e}")
            if line is None:
                break
            outcome = callback(line)
            if isinstance(outcome, Ok):
                if outcome.value is False:
                    break
            elif isinstance(outcome, Err):
                return outcome
            else:
                raise RuntimeError(
                    "stdin_each_line: callback must return Result[Bool, String]"
                )
        return Ok(None)
    import sys as _sys

    if _sys.stdin is None:
        return Err("stdin is not available")

    def answered(line: str) -> Any:
        outcome = callback(line)
        _geno_flush_output()
        return outcome

    _geno_flush_output()
    buffered = getattr(_sys.stdin, "buffer", None)
    if buffered is not None:
        return _stream_limited_utf8_bytes_lines(buffered, answered, "stdin_each_line")
    return _stream_limited_text_lines(_sys.stdin, answered, "stdin_each_line")


# =============================================================================
# Environment Variable Builtins (lazy import to avoid sandbox violations)
# =============================================================================


def env_get(name: str):
    """Return the value of an environment variable, or None if unset."""
    _require_cap("env", "env_get")
    host = _geno_host_module("env")
    if host is not None:
        # Isolated `geno run`: only allowed names, from the caller's snapshot.
        found = host.lookup("env_get", name)
        if found is None:
            return None_
        return _check_collection_size(Some(found))
    import os

    value = os.environ.get(name)
    if value is None:
        return None_
    return _check_collection_size(Some(value))


def env_get_or(name: str, default: str) -> str:
    """Return the value of an environment variable, or a default if unset."""
    _require_cap("env", "env_get_or")
    host = _geno_host_module("env")
    if host is not None:
        # Isolated `geno run`: only allowed names, from the caller's snapshot.
        found = host.lookup("env_get_or", name)
        chosen = default if found is None else found
        _check_string_result_size("env_get_or", len(chosen))
        return chosen
    import os

    result = os.environ.get(name, default)
    _check_string_result_size("env_get_or", len(result))
    return result


def cli_args():
    """Return command-line arguments passed after '--' to the program."""
    _require_cap("env", "cli_args")
    host = _geno_host_module("env")
    if host is not None:
        # Isolated `geno run`: the parent's request supplies the arguments.
        return _check_collection_size(list(host.program_args))
    import json as _json
    import os
    import sys

    # In sandbox mode, args are forwarded via env var
    env_args = os.environ.get("GENO_CLI_ARGS")
    if env_args:
        return _check_collection_size(_json.loads(env_args))
    # In standalone compiled mode, read sys.argv directly
    argv = sys.argv
    if "--" in argv:
        idx = argv.index("--")
        return _check_collection_size(list(argv[idx + 1 :]))
    return []


# =============================================================================
# Runtime failure reports (proposal 0018)
# =============================================================================
#
# A compiled program with a `main` defines `_GENO_TRACE`, a table that maps
# host lines back to Geno source (geno/runtime_report.py's TraceRecorder
# documents the records), and `_geno_trace_anchor`, whose `def` line is the
# table's host line 0. When a failure escapes `main`, the standalone guard
# calls `_geno_report_uncaught`, as `http_listen` does for a failed route
# handler; the default `geno run` lane's trusted worker
# imports `_geno_failure_report` from this module and never uses the copy in
# the program's namespace. Mapping reads only host objects (the traceback,
# its frames and code objects) and the table, which it treats as untrusted
# data: anything malformed raises, and the caller then reports the message
# alone. These copies of geno/runtime_report.py's constants and text layout
# keep compiled output standalone; geno/tests/test_trace_table.py pins that
# they agree.

_GENO_TRACE: str
_geno_trace_anchor: Any
_GENO_STACK_HEAD = 10
_GENO_STACK_TAIL = 10
_GENO_STACK_HEADER = "Stack trace (most recent call last):"
_GENO_TRACE_AWAIT_KEY = "<await>"
_GENO_TRACE_CALL_KEY = "<call>"


def _geno_trace_text(field: str) -> str:
    """Undo the trace table's escaping of one text field."""
    if "\\" not in field:
        return field
    out = []
    index = 0
    size = len(field)
    while index < size:
        char = field[index]
        if char == "\\" and index + 1 < size:
            escaped = field[index + 1]
            out.append("\t" if escaped == "t" else "\n" if escaped == "n" else escaped)
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


_GENO_FUNCTION_TYPE = type(_geno_trace_text)


def _geno_parse_trace(table: str) -> Any:
    """Parse a version-1 trace table; raises ValueError when malformed."""
    records = table.split("\n")
    if not records or records[0] != "G\t1":
        raise ValueError("unsupported runtime trace table")
    files: dict[int, str] = {}
    functions = []
    statements: dict[int, Any] = {}
    marks = []
    candidates: dict[int, Any] = {}
    end = None
    for record in records[1:]:
        fields = record.split("\t")
        kind = fields[0]
        if kind == "F" and len(fields) == 3:
            files[int(fields[1])] = _geno_trace_text(fields[2])
        elif kind == "D" and len(fields) == 5:
            functions.append(
                (
                    int(fields[1]),
                    int(fields[2]),
                    _geno_trace_text(fields[3]),
                    _geno_trace_text(fields[4]),
                )
            )
        elif kind == "T" and len(fields) == 5:
            statements[int(fields[1])] = (
                files[int(fields[2])],
                int(fields[3]),
                int(fields[4]),
            )
        elif kind == "S" and len(fields) == 3:
            marks.append((int(fields[1]), int(fields[2])))
        elif kind == "C" and len(fields) == 5:
            candidates.setdefault(int(fields[1]), []).append(
                (_geno_trace_text(fields[2]), int(fields[3]), int(fields[4]))
            )
        elif kind == "E" and len(fields) == 2:
            end = int(fields[1])
        else:
            raise ValueError("malformed runtime trace record")
    if end is None:
        raise ValueError("runtime trace table has no end record")
    return functions, statements, marks, candidates, end


def _geno_trace_function(functions: Any, line: int) -> Any:
    """The innermost function range containing host *line*, if any."""
    found = None
    for function in functions:
        if function[0] <= line < function[1] and (
            found is None or function[0] >= found[0]
        ):
            found = function
    return found


def _geno_trace_statement(marks: Any, line: int) -> int:
    """The statement host *line* belongs to (-1: none)."""
    low = 0
    high = len(marks)
    while low < high:
        middle = (low + high) // 2
        if marks[middle][0] <= line:
            low = middle + 1
        else:
            high = middle
    return marks[low - 1][1] if low else -1


def _geno_trace_site(path: str, sites: Any) -> Any:
    """The one position all of *sites* share, or ``None``."""
    if not sites:
        return None
    line, column = sites[0][1], sites[0][2]
    for site in sites:
        if site[1] != line or site[2] != column:
            return None
    return (path, line, column)


def _geno_trace_position(
    statement: Any,
    sites: Any,
    key: Any,
    callee: Any,
    namespace: Any,
    direct: bool,
    function_names: Any,
    overflow: bool = False,
) -> Any:
    """Where execution was in *statement*: a call site, or its start.

    A position is chosen only when exactly one site of the statement can
    have made the call. A candidate whose key names the callee can; so can
    every call through a function value (``<call>``) when the callee is
    something a function value holds: a Geno function (one of
    *function_names*, the table's host names) or a builtin. Runtime helpers,
    prelude names that start with ``_`` and that no Geno function has, are
    never function values (no builtin name starts with ``_``). Several
    possible sites leave the statement's start: the right line, a coarser
    column.

    *overflow*, for a host stack overflow raised in the frame itself: the
    overflow happened at the statement's one call of a Geno function (or
    through a function value), where the interpreter reports its recursion
    limit too.
    """
    if statement is None:
        return None
    path = statement[0]
    if key is None and overflow:
        position = _geno_trace_site(
            path,
            [
                site
                for site in sites
                if site[0] in function_names or site[0] == _GENO_TRACE_CALL_KEY
            ],
        )
        return statement if position is None else position
    if key is not None:
        found = []
        for site in sites:
            if site[0] == key:
                found.append(site)
            elif callee is not None:
                value = namespace.get(site[0])
                if type(value) is _GENO_FUNCTION_TYPE and value.__code__ is callee:
                    found.append(site)
        calls = [site for site in sites if site[0] == _GENO_TRACE_CALL_KEY]
        if found:
            if key in function_names or not key.startswith("_"):
                # The callee may have been reached through a function value
                # as well as by name.
                found.extend(calls)
            position = _geno_trace_site(path, found)
            return statement if position is None else position
        # A callee no candidate names was reached through a function value
        # (a parameter or a local): the statement's one indirect call.
        position = _geno_trace_site(path, calls)
        if position is not None:
            return position
    if direct or key in ("_first_await", "_later_await"):  # of _GenoAsync
        # An awaited `Async` made elsewhere: positioned at the `await`.
        awaits = [site for site in sites if site[0] == _GENO_TRACE_AWAIT_KEY]
        if len(awaits) == 1:
            return (path, awaits[0][1], awaits[0][2])
    return statement


def _geno_failure_report(exc: Any, table: Any, anchor: Any) -> Any:
    """Map *exc*'s traceback through the trace *table* (proposal 0018).

    Returns ``(frames, omitted, location)``: the Geno frames outermost
    first, each ``(name, position)`` with ``position`` a
    ``(path, line, column)`` tuple or ``None``, bounded to the first
    ``_GENO_STACK_HEAD`` and the last ``_GENO_STACK_TAIL`` frames with
    ``omitted`` frames left out between them; and the failure location,
    the innermost frame's position.

    A frame is program code only when its globals are the program's
    namespace, its file is the anchor's and its line lies inside a Geno
    function's range: the trusted worker's own functions share the file
    name ``<string>`` but not the globals, and prelude functions share the
    globals but not the file or lines. Of those body frames, a Geno frame
    is one whose code is the function the range names; lambdas, the
    ``ensures`` body helper and comprehensions are transparent. Frame i is
    positioned where its last body frame before frame i+1 was: at the
    candidate site of the callee it was calling there, or at the start of
    the statement.
    """
    functions, statements, marks, candidates, end = _geno_parse_trace(table)
    code = anchor.__code__
    namespace = anchor.__globals__
    filename = code.co_filename
    base = code.co_firstlineno
    owners: dict[int, Any] = {}
    # Each body frame: [host line, code name, callee code, callee name].
    body = []
    previous_was_body = False
    trace = exc.__traceback__
    while trace is not None:
        frame = trace.tb_frame
        frame_code = frame.f_code
        lineno = trace.tb_lineno
        owner = None
        if (
            frame.f_globals is namespace
            and frame_code.co_filename == filename
            and isinstance(lineno, int)
            and 0 <= lineno - base < end
        ):
            line = lineno - base
            if line not in owners:
                owners[line] = _geno_trace_function(functions, line)
            owner = owners[line]
        if owner is not None:
            body.append([lineno - base, frame_code.co_name, None, None, owner])
            previous_was_body = True
        else:
            if previous_was_body:
                body[-1][2] = frame_code
                body[-1][3] = frame_code.co_name
            previous_was_body = False
        trace = trace.tb_next
    geno = [
        index for index, entry in _builtin_enumerate(body) if entry[4][2] == entry[1]
    ]
    function_names = {function[2] for function in functions}
    frames = []
    for number, index in _builtin_enumerate(geno):
        if number + 1 < len(geno):
            following = body[geno[number + 1]]
            entry = body[geno[number + 1] - 1]
            direct = entry[2] is None
            key = following[1] if direct else entry[3]
            callee = None if direct else entry[2]
        else:
            entry = body[-1]
            direct = False
            key = entry[3]
            callee = entry[2]
        statement_id = _geno_trace_statement(marks, entry[0])
        position = _geno_trace_position(
            statements.get(statement_id),
            candidates.get(statement_id, ()),
            key,
            callee,
            namespace,
            direct,
            function_names,
            # The host ran out of stack making a call in this frame.
            key is None and isinstance(exc, RecursionError),
        )
        frames.append((body[index][4][3], position))
    location = frames[-1][1] if frames else None
    total = len(frames)
    if total <= _GENO_STACK_HEAD + _GENO_STACK_TAIL:
        return frames, 0, location
    kept = frames[:_GENO_STACK_HEAD] + frames[total - _GENO_STACK_TAIL :]
    return kept, total - _GENO_STACK_HEAD - _GENO_STACK_TAIL, location


def _geno_position_text(position: Any) -> str:
    return f"{position[0]}:{position[1]}:{position[2]}"


def _geno_report_lines(frames: Any, omitted: int, location: Any) -> list[str]:
    """The frame block of a runtime report, as geno/runtime_report.py renders it."""
    lines = []
    if frames:
        lines.append(_GENO_STACK_HEADER)
        for name, position in frames:
            if position is None:
                lines.append(f"  in {name}")
            else:
                lines.append(f"  {_geno_position_text(position)} in {name}")
        if omitted > 0:
            noun = "frame" if omitted == 1 else "frames"
            lines.insert(
                1 + min(_GENO_STACK_HEAD, len(frames)),
                f"  ... {omitted} {noun} omitted ...",
            )
    elif location is not None:
        lines.append(f"  at {_geno_position_text(location)}")
    return lines


def _geno_uncaught_message(exc: Any) -> str:
    """An uncaught failure's message: the worker's rule for compiled code."""
    detail = str(exc) or type(exc).__name__
    if isinstance(exc, RecursionError) and detail.startswith(
        "maximum recursion depth exceeded"
    ):
        # Running out of host stack has one text on every backend.
        return "Maximum recursion depth exceeded. Check for infinite recursion."
    if not isinstance(exc, RuntimeError):
        detail = type(exc).__name__ + ": " + detail
    return detail


def _geno_report_uncaught(exc: Any, table: Any, anchor: Any, stream: Any) -> None:
    """Print the Geno report of a failure that escaped ``main`` or a route handler.

    The frames come from the trace table; when the table or the mapping
    fails, the report is the message line alone, never a host traceback.
    That needs ``GENO_TRACEBACK=host``, for debugging Geno itself.
    """
    import os

    try:
        message = _geno_uncaught_message(exc)
    except Exception:
        message = type(exc).__name__
    try:
        lines = _geno_report_lines(*_geno_failure_report(exc, table, anchor))
    except Exception:
        lines = []
    lines.append("Runtime Error: " + message)
    stream.write("\n".join(lines) + "\n")
    if os.environ.get("GENO_TRACEBACK") == "host":
        import traceback

        print("Host traceback (GENO_TRACEBACK=host):", file=stream)
        traceback.print_exception(exc, file=stream)


# =============================================================================
# Generated Code Follows
# =============================================================================
