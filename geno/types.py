"""
Geno Type System
===================

Type representations used by the type checker.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, ClassVar, NamedTuple, Optional, cast

from .tokens import SourceLocation


class GenoTypeError(Exception):
    """Exception raised for Geno type errors.

    Named ``GenoTypeError`` to avoid shadowing Python's built-in ``TypeError``.
    The old name ``TypeError`` is kept as an alias for backward compatibility.
    """

    def __init__(
        self, message: str, location: SourceLocation, error_code=None, fixes=()
    ):
        self.message = message
        self.location = location
        self.error_code = error_code
        # Edits that resolve the error, when the correction is unambiguous
        # (geno.diagnostics.Fix).
        self.fixes = tuple(fixes)
        super().__init__(f"{location}: Type Error: {message}")


class TypeErrors(GenoTypeError):
    """Exception containing multiple Geno type errors."""

    def __init__(self, errors: list[GenoTypeError]) -> None:
        if not errors:
            raise ValueError("TypeErrors requires at least one error")
        self.errors = errors
        first = errors[0]
        super().__init__(first.message, first.location, first.error_code)

    def __str__(self) -> str:
        return "\n".join(str(error) for error in self.errors)


# Backward-compatibility alias
TypeError = GenoTypeError


# =============================================================================
# Type Representation
# =============================================================================


# The most parts a type may have when written out, and the most levels. Types
# share parts, so a short program can build one that would fill a disk.
MAX_TYPE_PARTS = 1000
MAX_TYPE_LEVELS = 200

# How many parts of a type a message shows before it writes `...`.
_SHOWN_TYPE_PARTS = 40


@dataclass(frozen=True)
class Type:
    """Base class for internal type representation.

    ``str()`` writes a type out in full, as keys need it. In an f-string, as in
    a message, a large type is abridged.
    """

    # Set on a type object by ``type_facts``.
    _facts: ClassVar["TypeFacts | None"] = None

    def __format__(self, spec: str) -> str:
        return format(str(_abridged(self, _SHOWN_TYPE_PARTS)), spec)


@dataclass(frozen=True)
class IntType(Type):
    def __str__(self) -> str:
        return "Int"


@dataclass(frozen=True)
class FloatType(Type):
    def __str__(self) -> str:
        return "Float"


@dataclass(frozen=True)
class BoolType(Type):
    def __str__(self) -> str:
        return "Bool"


@dataclass(frozen=True)
class StringType(Type):
    def __str__(self) -> str:
        return "String"


@dataclass(frozen=True)
class BytesType(Type):
    def __str__(self) -> str:
        return "Bytes"


@dataclass(frozen=True)
class UnitType(Type):
    def __str__(self) -> str:
        return "Unit"


@dataclass(frozen=True)
class ListType(Type):
    element_type: Type

    def __str__(self) -> str:
        return f"List[{self.element_type!s}]"


@dataclass(frozen=True)
class ArrayType(Type):
    element_type: Type

    def __str__(self) -> str:
        return f"Array[{self.element_type!s}]"


@dataclass(frozen=True)
class OptionType(Type):
    value_type: Type

    def __str__(self) -> str:
        return f"Option[{self.value_type!s}]"


@dataclass(frozen=True)
class ResultType(Type):
    ok_type: Type
    err_type: Type

    def __str__(self) -> str:
        return f"Result[{self.ok_type!s}, {self.err_type!s}]"


@dataclass(frozen=True)
class TupleType(Type):
    element_types: tuple[Type, ...]

    def __str__(self) -> str:
        types = ", ".join(str(t) for t in self.element_types)
        return f"({types})"


@dataclass(frozen=True)
class FuncType(Type):
    param_types: tuple[Type, ...]
    return_type: Type
    effects: frozenset[str] = frozenset()
    # Why the target being checked cannot call this function, for an extern
    # with no way to run there (proposal 0025). Not part of the type's
    # identity: it only marks where a use must be rejected.
    unavailable: str | None = field(default=None, compare=False, repr=False)
    # Streaming higher-order builtins (e.g. fs_each_line) invoke their callback
    # immediately and propagate whatever effects the callback performs.
    effect_polymorphic: bool = field(default=False, compare=False, repr=False)

    def __str__(self) -> str:
        params = ", ".join(str(t) for t in self.param_types)
        base = f"({params}) -> {self.return_type!s}"
        if self.effects:
            return f"{base} with {', '.join(sorted(self.effects))}"
        return base


@dataclass(frozen=True)
class MapType(Type):
    key_type: Type
    value_type: Type

    def __str__(self) -> str:
        return f"Map[{self.key_type!s}, {self.value_type!s}]"


@dataclass(frozen=True)
class MutableMapType(Type):
    key_type: Type
    value_type: Type

    def __str__(self) -> str:
        return f"MutableMap[{self.key_type!s}, {self.value_type!s}]"


@dataclass(frozen=True)
class VecType(Type):
    element_type: Type

    def __str__(self) -> str:
        return f"Vec[{self.element_type!s}]"


@dataclass(frozen=True)
class SetType(Type):
    element_type: Type

    def __str__(self) -> str:
        return f"Set[{self.element_type!s}]"


# Names the checker makes up: `__fresh_T_3` for a type nothing has decided yet,
# and `__arg0_T` for a `T` it keeps apart from another one.
_FRESH_TYPE_VAR = re.compile(r"__fresh_[A-Za-z]+_\d+")
_RENAMED_PREFIX = re.compile(r"\b(?:__(?!fresh_)[a-z]+(?:_arg)?\d*_)+(?=\w)")


@dataclass(frozen=True)
class TypeVar(Type):
    """Type variable for polymorphism.

    ``numeric`` marks the one the arithmetic builtins use: it stands for
    ``Int`` or ``Float`` only. A user's parameter named ``Num`` is not one.
    """

    name: str
    numeric: bool = False

    def __str__(self) -> str:
        """The name as a diagnostic shows it, without what the checker made up."""
        return _FRESH_TYPE_VAR.sub("_", _RENAMED_PREFIX.sub("", self.name))


# Built-in bounds a type parameter can declare, and what each one implies:
# a `Num` is `Int` or `Float`, so it is ordered; every ordered type (`Int`,
# `Float`, `String`) is hashable.
BUILTIN_BOUNDS: dict[str, frozenset[str]] = {
    "Num": frozenset({"Num", "Ord", "Hash"}),
    "Ord": frozenset({"Ord", "Hash"}),
    "Hash": frozenset({"Hash"}),
}


def close_bounds(bounds: "Iterable[str]") -> frozenset[str]:
    """Add the built-in bounds that *bounds* imply."""
    closed: set[str] = set()
    for bound in bounds:
        closed |= BUILTIN_BOUNDS.get(bound, frozenset({bound}))
    return frozenset(closed)


@dataclass(frozen=True)
class TypeParam(Type):
    """A generic function's type parameter, seen from inside that function.

    Callers see ``func f[T](x: T) -> T`` as ``(T) -> T`` over a ``TypeVar``
    they instantiate per call. The body sees ``T`` as this rigid type
    instead: an opaque type equal only to itself, so the body cannot assume
    anything about the values it receives beyond its *bounds* (built-in
    bounds closed under implication, plus trait names).
    """

    name: str
    bounds: frozenset[str] = frozenset()

    def __str__(self) -> str:
        return self.name

    def has_bound(self, bound: str) -> bool:
        return bound in self.bounds


@dataclass(frozen=True)
class BoundCall:
    """A trait method that a generic function runs on a type parameter's values.

    ``parameter`` is the position among the function's type parameters.
    ``module`` is the one the call is in, whose trait it names, or ``None``
    for the module being checked.
    """

    parameter: int
    module: str | None
    trait: str
    method: str


@dataclass(frozen=True)
class GenericSignature:
    """A generic function as its callers see it, for checking each use.

    ``module`` is the defining module, or ``None`` for the module being
    checked; ``bounds`` lists each type parameter's declared bounds.
    ``bound_calls`` are the trait methods a call runs on values of the type
    parameters, known once the defining module's functions are checked.
    """

    module: str | None
    name: str
    type_params: tuple[str, ...]
    bounds: tuple[tuple[str, ...], ...] = ()
    bound_calls: tuple[BoundCall, ...] = ()

    def bounds_of(self, index: int) -> tuple[str, ...]:
        return self.bounds[index] if index < len(self.bounds) else ()


@dataclass(frozen=True)
class GenericInstance:
    """Which generic function a call or reference uses, and at which types.

    The type checker attaches one to every call of a user-defined generic
    function and every reference to one used as a value. ``module`` names the
    module that defines the function, or is ``None`` for the module being
    checked. ``type_args`` follow the function's type parameter order; an
    argument no context determined is left as a ``TypeVar``.
    """

    module: str | None
    name: str
    type_params: tuple[str, ...]
    type_args: tuple["Type", ...]


@dataclass(frozen=True)
class UserType(Type):
    """User-defined type."""

    name: str
    type_args: tuple[Type, ...] = ()
    # The constructor registry uses the defining module even for an aliased
    # import. Keep the unqualified spelling in diagnostics.
    definition_scope: str = field(default="", repr=False)

    def __str__(self) -> str:
        if self.type_args:
            args = ", ".join(str(t) for t in self.type_args)
            return f"{self.name}[{args}]"
        return self.name


@dataclass(frozen=True)
class AnyType(Type):
    """Type for holes and unknown types."""

    def __str__(self) -> str:
        return "_"


@dataclass(frozen=True)
class NeverType(Type):
    """Bottom type for divergent expressions (panic, unreachable branches).

    Assignable TO any type (a divergent expression can appear anywhere a
    value is expected), but no value can be assigned FROM NeverType.
    """

    def __str__(self) -> str:
        return "Never"


@dataclass(frozen=True)
class ModuleType(Type):
    """Type representing an imported module namespace."""

    module_name: str

    def __str__(self) -> str:
        return f"Module({self.module_name})"


@dataclass(frozen=True)
class AsyncType(Type):
    """Async[T] — the type of an async computation returning T."""

    result_type: Type

    def __str__(self) -> str:
        return f"Async[{self.result_type!s}]"


class TypeFacts(NamedTuple):
    """What the checker asks of a type again and again.

    ``parts`` and ``levels`` measure the type written out, where a part it
    shares counts each time. ``variables`` are the type variables in it.
    ``converts`` says that a value of another type can stand for a part of it:
    an Int for a Float, a function with fewer effects, an expression that never
    returns for anything.
    """

    parts: int = 1
    levels: int = 1
    variables: frozenset[TypeVar] = frozenset()
    has_any: bool = False
    converts: bool = False


_LEAF_FACTS = TypeFacts()
_ANY_FACTS = TypeFacts(has_any=True)
_CONVERTING_FACTS = TypeFacts(converts=True)
_NO_VARIABLES: frozenset[TypeVar] = frozenset()
_CONVERTING_TYPES: frozenset[type[Type]] = frozenset({FloatType, NeverType, FuncType})


def type_facts(t: Type) -> TypeFacts:
    """The facts of *t*, worked out once for each type object."""
    if t._facts is not None:
        return t._facts
    cls = type(t)
    decomposed = None if cls in _SIMPLE_LEAF_TYPES else type_children(t)
    if decomposed is None:
        if cls is TypeVar:
            found = TypeFacts(variables=frozenset({cast(TypeVar, t)}))
        elif cls is AnyType:
            found = _ANY_FACTS
        else:
            found = _CONVERTING_FACTS if cls in _CONVERTING_TYPES else _LEAF_FACTS
    else:
        parts, levels, variables, has_any = 1, 1, _NO_VARIABLES, False
        converts = cls in _CONVERTING_TYPES
        for child in decomposed[0]:
            if type(child) in _SIMPLE_LEAF_TYPES:
                parts += 1
                converts = converts or type(child) in _CONVERTING_TYPES
                continue
            facts = child._facts or type_facts(child)
            parts += facts.parts
            if facts is _LEAF_FACTS:
                continue
            levels = max(levels, facts.levels)
            variables = variables | facts.variables if variables else facts.variables
            has_any = has_any or facts.has_any
            converts = converts or facts.converts
        found = TypeFacts(parts, levels + 1, variables, has_any, converts)
    object.__setattr__(t, "_facts", found)
    return found


def _abridged(t: Type, room: int) -> Type:
    """*t* with ``...`` for what does not fit in about *room* parts."""
    if type_facts(t).parts <= room:
        return t
    decomposed = type_children(t)
    if decomposed is None or room < 2:
        return UserType("...")
    children, rebuild = decomposed
    room -= 1
    shown = []
    for index, child in enumerate(children):
        share = room // (len(children) - index)
        shown.append(_abridged(child, share))
        room -= min(type_facts(child).parts, share)
    return rebuild(tuple(shown))


# =============================================================================
# Structural type traversal
# =============================================================================


_SIMPLE_LEAF_TYPES: frozenset[type[Type]] = frozenset(
    {
        IntType,
        FloatType,
        StringType,
        BytesType,
        BoolType,
        UnitType,
        NeverType,
    }
)
_UNARY_CONTAINER_TYPES: frozenset[type[Type]] = frozenset(
    {ListType, ArrayType, SetType, VecType}
)
_MAP_CONTAINER_TYPES: frozenset[type[Type]] = frozenset({MapType, MutableMapType})


def type_children(
    t: Type,
) -> tuple[tuple[Type, ...], Callable[[tuple[Type, ...]], Type]] | None:
    """Decompose a compound type into (children, rebuild).

    Returns ``None`` for leaf types.  For compound types the *rebuild*
    callable accepts a tuple of new children (same length as the
    returned *children*) and produces the same type constructor with
    updated children.

    Adding a new ``Type`` subclass with child types requires updating
    ``type_children``, ``map_type``, and ``any_child`` together.
    """
    cls: Any = type(t)
    t_any: Any = t
    if (
        cls in _SIMPLE_LEAF_TYPES
        or cls is TypeVar
        or cls is AnyType
        or cls is TypeParam
    ):
        return None
    if cls in _UNARY_CONTAINER_TYPES:
        return (t_any.element_type,), lambda cs, _c=cls: _c(cs[0])
    if cls is OptionType:
        return (t_any.value_type,), lambda cs: OptionType(cs[0])
    if cls is AsyncType:
        return (t_any.result_type,), lambda cs: AsyncType(cs[0])
    if cls is ResultType:
        return (t_any.ok_type, t_any.err_type), lambda cs: ResultType(cs[0], cs[1])
    if cls in _MAP_CONTAINER_TYPES:
        return (t_any.key_type, t_any.value_type), lambda cs, _c=cls: _c(cs[0], cs[1])
    if cls is TupleType:
        return tuple(t_any.element_types), lambda cs: TupleType(cs)
    if cls is FuncType:
        n = len(t_any.param_types)
        children = (*t_any.param_types, t_any.return_type)
        return children, lambda cs: FuncType(
            cs[:n],
            cs[n],
            t_any.effects,
            t_any.unavailable,
        )
    if cls is UserType:
        if t_any.type_args:
            return t_any.type_args, lambda cs: UserType(
                t_any.name,
                cs,
                t_any.definition_scope,
            )
        return None
    return None


def map_type(t: Type, f: Callable[[Type], Type]) -> Type:
    """Apply *f* to every child type and reconstruct the parent when changed."""
    cls: Any = type(t)
    if (
        cls in _SIMPLE_LEAF_TYPES
        or cls is TypeVar
        or cls is AnyType
        or cls is TypeParam
    ):
        return t
    t_any: Any = t
    if cls is UserType:
        args = t_any.type_args
        if not args:
            return t
        new_args = tuple(f(c) for c in args)
        if all(a is b for a, b in zip(new_args, args)):
            return t
        return UserType(t_any.name, new_args, t_any.definition_scope)
    if cls in _UNARY_CONTAINER_TYPES:
        elem = t_any.element_type
        new_elem = f(elem)
        return t if new_elem is elem else cast(Type, cls(new_elem))
    if cls is OptionType:
        val = t_any.value_type
        new_val = f(val)
        return t if new_val is val else OptionType(new_val)
    if cls is ResultType:
        ok = t_any.ok_type
        err = t_any.err_type
        new_ok = f(ok)
        new_err = f(err)
        return t if (new_ok is ok and new_err is err) else ResultType(new_ok, new_err)
    if cls in _MAP_CONTAINER_TYPES:
        kt = t_any.key_type
        vt = t_any.value_type
        new_kt = f(kt)
        new_vt = f(vt)
        return t if (new_kt is kt and new_vt is vt) else cast(Type, cls(new_kt, new_vt))
    if cls is TupleType:
        elems = t_any.element_types
        new_elems = tuple(f(c) for c in elems)
        if all(a is b for a, b in zip(new_elems, elems)):
            return t
        return TupleType(new_elems)
    if cls is FuncType:
        params = t_any.param_types
        ret = t_any.return_type
        new_params = tuple(f(c) for c in params)
        new_ret = f(ret)
        if new_ret is ret and all(a is b for a, b in zip(new_params, params)):
            return t
        return FuncType(new_params, new_ret, t_any.effects, t_any.unavailable)
    if cls is AsyncType:
        res = t_any.result_type
        new_res = f(res)
        return t if new_res is res else AsyncType(new_res)
    return t


def any_child(t: Type, pred: Callable[[Type], bool]) -> bool:
    """Return ``True`` if *pred* holds for any child type of *t*."""
    cls = type(t)
    if (
        cls in _SIMPLE_LEAF_TYPES
        or cls is TypeVar
        or cls is AnyType
        or cls is TypeParam
    ):
        return False
    t_any: Any = t
    if cls is UserType:
        args = t_any.type_args
        return bool(args) and any(pred(c) for c in args)
    if cls in _UNARY_CONTAINER_TYPES:
        return pred(t_any.element_type)
    if cls is OptionType:
        return pred(t_any.value_type)
    if cls is ResultType:
        return pred(t_any.ok_type) or pred(t_any.err_type)
    if cls in _MAP_CONTAINER_TYPES:
        return pred(t_any.key_type) or pred(t_any.value_type)
    if cls is TupleType:
        return any(pred(c) for c in t_any.element_types)
    if cls is FuncType:
        return any(pred(c) for c in t_any.param_types) or pred(t_any.return_type)
    if cls is AsyncType:
        return pred(t_any.result_type)
    return False


# =============================================================================
# Type Environment
# =============================================================================


@dataclass
class TypeEnv:
    """Type environment mapping names to types."""

    bindings: dict[str, Type] = field(default_factory=dict)
    parent: Optional["TypeEnv"] = None
    mutable_vars: set[str] = field(default_factory=set)
    # A closure can capture an outer binding before this live frame acquires a
    # local of the same name. Later declarations must preserve that contract.
    captured_types: dict[str, Type] = field(default_factory=dict)
    captured_global_calls: set[str] = field(default_factory=set)
    captured_mutations: set[str] = field(default_factory=set)
    # Where each local of this scope is bound, kept only for tools that ask
    # the checker for ``binding_uses``.
    binding_locations: dict[str, SourceLocation] | None = None
    # Where each immutable local of this scope was declared by a `let`
    # statement, for the fix that changes it to `var`.
    let_locations: dict[str, SourceLocation] = field(default_factory=dict)

    def lookup(self, name: str) -> Type | None:
        """Look up a name in the environment."""
        scope = self.binding_scope(name)
        return None if scope is None else scope.bindings[name]

    def binding_scope(self, name: str) -> Optional["TypeEnv"]:
        """Return the scope owning the nearest binding, preserving its identity."""
        scope: TypeEnv | None = self
        while scope is not None and name not in scope.bindings:
            scope = scope.parent
        return scope

    def bind(self, name: str, type_: Type, mutable: bool = False) -> None:
        """Bind a name to a type."""
        self.bindings[name] = type_
        self.let_locations.pop(name, None)
        if mutable:
            self.mutable_vars.add(name)
        else:
            self.mutable_vars.discard(name)

    def is_mutable(self, name: str) -> bool:
        """Check whether the nearest enclosing binding of ``name`` is mutable.

        Scope resolution must stop at the first scope that binds ``name`` —
        otherwise a child `let` that shadows a parent `var` would still be
        treated as mutable (see issue #656, F-0001).
        """
        if name in self.bindings:
            return name in self.mutable_vars
        if self.parent:
            return self.parent.is_mutable(name)
        return False

    def child(self) -> "TypeEnv":
        """Create a child environment."""
        return TypeEnv(parent=self)


@dataclass
class TypeDefInfo:
    """Information about a user-defined type."""

    name: str
    type_params: list[str]
    variants: dict[str, list[tuple[str, Type]]]  # variant_name -> [(field_name, type)]
    invariant_params: frozenset[int] = field(default_factory=frozenset)
    json_constructor_scope: str = ""
    json_rename_all: str | None = None
    json_unknown: str = "ignore"
    variant_json_names: dict[str, str] = field(default_factory=dict)
    field_json_names: dict[tuple[str, str], str] = field(default_factory=dict)
    field_defaults: dict[tuple[str, str], Any] = field(default_factory=dict)
