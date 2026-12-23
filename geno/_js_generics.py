"""Specialize generic functions for the JavaScript backend.

JavaScript has one number type, so a ``Float`` holding ``2.0`` and an ``Int``
holding ``2`` are the same runtime value. The JS backend therefore formats a
number by its static type, which the Python backend and the interpreter never
need to. Inside the body of ``func show[T](x: T)`` the static type of ``x`` is
the opaque ``T``, so a single compiled body would print ``show(2.0)`` as
``2`` where every other backend prints ``2.0``. A tuple and a ``List`` are the
same JavaScript array in the same way.

This module plans one extra copy of a generic function for each distinct way
its type arguments involve ``Float`` or a tuple, and the backend compiles each
copy with the type parameters replaced by those arguments. Instantiations that
involve neither share the ordinary, erased definition, so a program that never
passes one through a type parameter compiles exactly as before.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from .ast_nodes import (
    ExampleClause,
    FieldAccess,
    FunctionDef,
    Identifier,
    ImplDef,
    Program,
)
from .types import (
    AsyncType,
    FloatType,
    FuncType,
    GenericInstance,
    TupleType,
    Type,
    TypeParam,
    UserType,
    map_type,
    type_children,
)

# A generic function that keeps instantiating itself at ever larger types
# (``f[T]`` calling ``f[List[T]]``) would otherwise plan copies forever.
# Instantiations past this many per function use the erased definition.
MAX_SPECIALIZATIONS_PER_FUNCTION = 32
# So does an instantiation at a type of more than this many parts: calling
# ``f[(T, T)]`` doubles the type at every step.
MAX_TYPE_PARTS = 256

# So would a type that recurs at ever larger arguments (``N[A]`` holding an
# ``N[List[A]]``) ask for display code forever. Values nested past this many
# growing instances are formatted without their static types. The limit is
# lower because arguments can double each time (``N[(A, A)]``).
MAX_GROWING_TYPE_INSTANCES = 8

_ERASED = "_"


def representation_key(type_: Type) -> str:
    """Describe where *type_* holds a ``Float`` or a tuple, or ``"_"`` if nowhere.

    Function and async types are opaque inside a generic body: it can pass
    such a value along but never call or await it, so what they return does
    not change how the body formats anything.
    """
    if isinstance(type_, FloatType):
        return "F"
    if isinstance(type_, (FuncType, AsyncType)):
        return _ERASED
    parts = type_children(type_)
    if parts is None:
        return _ERASED
    children = [representation_key(child) for child in parts[0]]
    if not isinstance(type_, TupleType) and all(child == _ERASED for child in children):
        return _ERASED
    # Two modules can each define a type of one name.
    name = getattr(type_, "definition_scope", "") or getattr(type_, "name", "")
    label = type(type_).__name__ + str(name)
    return f"{label}[{','.join(children)}]"


def _type_size(type_: Type) -> int:
    parts = type_children(type_)
    return 1 if parts is None else 1 + sum(map(_type_size, parts[0]))


def outgrows_instances(type_: UserType, active: Iterable[UserType]) -> bool:
    """Whether *type_* is the next step of an endless growth through *active*,
    the instances whose fields are being described."""
    size = _type_size(type_)
    smaller = sum(t.name == type_.name and _type_size(t) < size for t in active)
    return smaller >= MAX_GROWING_TYPE_INSTANCES


def _is_small(type_: Type) -> bool:
    stack = [type_]
    for _ in range(MAX_TYPE_PARTS):
        parts = type_children(stack.pop())
        if parts is not None:
            stack.extend(parts[0])
        if not stack:
            return True
    return False


def substitute_type_params(type_: Type, subst: Mapping[str, Type]) -> Type:
    """Replace each rigid type parameter named in *subst* inside *type_*."""
    if not subst:
        return type_
    if isinstance(type_, TypeParam):
        return subst.get(type_.name, type_)
    return map_type(type_, lambda child: substitute_type_params(child, subst))


def _erase_shared_parts(type_: Type) -> Type:
    """Make each part of *type_* opaque that its ``representation_key`` omits.

    Instantiations that differ only in such parts share one copy, which must
    not be compiled for the parts of the one that asked for it first.
    """
    if representation_key(type_) == _ERASED:
        return TypeParam("$")
    return map_type(type_, _erase_shared_parts)


@dataclass
class Specialization:
    """One planned copy of a generic function."""

    export_name: str
    subst: dict[str, Type]


@dataclass
class SpecializationPlan:
    """The copies to compile, keyed by ``(defining module, function name)``.

    The module is ``None`` for a single-program compile.
    """

    by_function: dict[tuple[str | None, str], dict[tuple[str, ...], Specialization]] = (
        field(default_factory=dict)
    )
    _generic_defs: dict[tuple[str | None, str], FunctionDef] = field(
        default_factory=dict
    )
    # Copies planned so far of all functions of a name. A module can reach
    # copies from several modules, so their names differ project-wide.
    _copies: Counter[str] = field(default_factory=Counter)

    def specializations(self, module: str | None, name: str) -> list[Specialization]:
        return list(self.by_function.get((module, name), {}).values())

    def lookup(
        self,
        instance: GenericInstance,
        subst: Mapping[str, Type],
        current_module: str | None,
    ) -> str | None:
        """Return the copy an instance resolves to, or ``None`` for the base."""
        target = self._target(instance, current_module)
        if target is None:
            return None
        key = self._key(instance, subst)
        if key is None:
            return None
        spec = self.by_function.get(target, {}).get(key)
        return None if spec is None else spec.export_name

    def _target(
        self, instance: GenericInstance, current_module: str | None
    ) -> tuple[str | None, str] | None:
        module = instance.module if instance.module is not None else current_module
        target = (module, instance.name)
        return target if target in self._generic_defs else None

    @staticmethod
    def _key(
        instance: GenericInstance, subst: Mapping[str, Type]
    ) -> tuple[str, ...] | None:
        args = [substitute_type_params(arg, subst) for arg in instance.type_args]
        if not all(_is_small(arg) for arg in args):
            return None
        key = tuple(representation_key(arg) for arg in args)
        return None if all(part == _ERASED for part in key) else key

    def _request(
        self,
        instance: GenericInstance,
        subst: Mapping[str, Type],
        current_module: str | None,
    ) -> tuple[str | None, FunctionDef, Specialization] | None:
        target = self._target(instance, current_module)
        if target is None:
            return None
        key = self._key(instance, subst)
        if key is None:
            return None
        specs = self.by_function.setdefault(target, {})
        if key in specs:
            return None
        if len(specs) >= MAX_SPECIALIZATIONS_PER_FUNCTION:
            return None
        defn = self._generic_defs[target]
        self._copies[defn.name] += 1
        spec = Specialization(
            export_name=f"{defn.name}$g{self._copies[defn.name]}",
            subst={
                param: _erase_shared_parts(substitute_type_params(arg, subst))
                for param, arg, part in zip(defn.type_params, instance.type_args, key)
                if part != _ERASED
            },
        )
        specs[key] = spec
        return target[0], defn, spec


def _generic_references(node: Any, examples: bool = False) -> Iterator[GenericInstance]:
    """Yield the generic instances named anywhere inside *node*.

    Instances live on the identifier or module field access that names the
    function, whether it is called or used as a value. Example clauses are
    skipped unless *examples*: only a test-harness build compiles them, and
    there an example also names the instance of its own function that its
    inputs choose.
    """
    stack = [node]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (list, tuple)):
            stack.extend(current)
            continue
        if isinstance(current, (Identifier, FieldAccess)) or (
            examples and isinstance(current, ExampleClause)
        ):
            instance = getattr(current, "_generic_instance", None)
            if instance is not None:
                yield instance
        if not hasattr(current, "__dict__"):
            continue
        for name, value in vars(current).items():
            if name.startswith("_") or (name == "examples" and not examples):
                continue
            if not isinstance(value, (str, int, float, bool, type(None))):
                stack.append(value)


def plan_specializations(
    modules: Iterable[tuple[str | None, Program]],
    *,
    examples: bool = False,
) -> SpecializationPlan:
    """Plan every copy the compiled program can reach.

    That is every copy named by non-generic code or by a generic function's
    erased body, and then by the copies those need. With *examples* (a
    test-harness build), also every copy an example clause names.
    """
    plan = SpecializationPlan()
    module_list = list(modules)
    for module, program in module_list:
        for defn in program.definitions:
            if isinstance(defn, FunctionDef) and defn.type_params:
                plan._generic_defs[(module, defn.name)] = defn

    if not plan._generic_defs:
        return plan

    # First come, first served: a call that recurs at ever larger types must not
    # use up the copies of the function that other calls need.
    work: deque[tuple[str | None, FunctionDef, Specialization]] = deque()
    refs_cache: dict[int, tuple[GenericInstance, ...]] = {}

    def visit(node: Any, subst: Mapping[str, Type], module: str | None) -> None:
        node_id = id(node)
        refs = refs_cache.get(node_id)
        if refs is None:
            refs = tuple(_generic_references(node, examples))
            refs_cache[node_id] = refs
        for instance in refs:
            requested = plan._request(instance, subst, module)
            if requested is not None:
                work.append(requested)

    for module, program in module_list:
        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                # A generic function's erased body is compiled too, and it may
                # call another generic function at concrete types.
                visit(defn, {}, module)
            elif isinstance(defn, ImplDef):
                visit(defn.methods, {}, module)

    while work:
        module, defn, spec = work.popleft()
        visit(defn, spec.subst, module)
    return plan
