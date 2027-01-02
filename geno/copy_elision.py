"""Static Copy Elision Analysis
==============================

Conservative whole-unit analysis answering whether a defensive value snapshot
(``_geno_deepcopy`` in compiled Python, ``_deepCopy`` in compiled JavaScript)
can be omitted without changing observable Geno value semantics.

In Geno, value-typed containers (``List``, ``Map``, ``Tuple``, ``Option``,
``Result``, and user-defined records/ADTs) obey value semantics while explicit
reference collections (``Array``, ``Vec``, ``MutableMap``, ``Set``) share
identity and are never copied by ``_geno_deepcopy`` / ``_deepCopy``.

Where every field write starts at a variable, ``writes_change_one_variable`` is
set and no value is copied deeply: the one-level copies that
``written_variables`` marks in the tree are enough. The rest of this analysis
serves the other programs, which write a field through the result of a call, as
in ``xs.head().x = 1``. There a defensive copy at a binding, assignment,
destructuring, field write, index write, or field default can be safely elided
whenever any of the following holds:

1. **Zero value-container writes in the compiled unit**: no
   ``FieldAssignStatement`` exists anywhere in the compiled program/project
   (and no untyped ``IndexAssignStatement`` exists on a non-reference target).
   Because Geno has no other in-place mutation of value containers, sharing
   immutable structures is observationally identical to copying them.
2. **Type cannot reach any mutated value container**: primitive scalars
   (``Int``, ``Float``, ``String``, ``Bytes``, ``Bool``, ``Unit``, ``Never``),
   functions, ``Async``, explicit reference containers (which runtime deepcopy
   already returns by identity), and compound/user types that cannot
   transitively reach any type written by a ``FieldAssignStatement``.
3. **Fresh alias-free expression**: literals, nullary constructors, f-strings,
   and container/constructor expressions whose own subexpressions are all
   fresh or copy-free cannot alias any previously bound mutable record.
4. **Pure non-escaping leaf function**: an immutable ``let`` inside a function
   with no writes, calls, lambdas, or awaits, whose return type cannot reach a
   mutated value container, can never observe or leak a mutation.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from .ast_nodes import (
    AssignStatement,
    AwaitExpr,
    BooleanLiteral,
    ConstructorCall,
    Expression,
    FieldAssignStatement,
    FloatLiteral,
    FStringExpr,
    FunctionCall,
    FunctionDef,
    FunctionType,
    ImportStatement,
    IndexAssignStatement,
    IntegerLiteral,
    LambdaExpr,
    ListComprehension,
    ListLiteral,
    MapLiteral,
    Pipeline,
    Program,
    SimpleType,
    StringLiteral,
    TupleExpr,
    TypeAlias,
    TypeAnnotation,
    TypeDef,
    TypeIdentifier,
    _public_ast_field_names,
)
from .mutation_ownership import CollectionGrowth, owned_growth
from .types import (
    AnyType,
    ArrayType,
    AsyncType,
    BoolType,
    BytesType,
    FloatType,
    FuncType,
    IntType,
    ListType,
    MapType,
    MutableMapType,
    NeverType,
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
)
from .written_variables import mark_reads

# Built-in type names whose runtime values are either immutable scalars or
# explicit reference collections (which _geno_deepcopy / _deepCopy return by
# identity without copying).
_COPY_FREE_TYPE_NAMES: frozenset[str] = frozenset(
    {
        "Int",
        "Float",
        "String",
        "Bytes",
        "Bool",
        "Unit",
        "Never",
        "Array",
        "Vec",
        "MutableMap",
        "Set",
        "Async",
    }
)

_COPY_FREE_TYPES: tuple[type[Type], ...] = (
    IntType,
    FloatType,
    StringType,
    BytesType,
    BoolType,
    UnitType,
    NeverType,
    FuncType,
    AsyncType,
    ArrayType,
    VecType,
    MutableMapType,
    SetType,
)


@dataclass(frozen=True)
class CopyElisionPlan:
    """Result of analyzing one compiled program or multi-module project."""

    has_field_writes: bool = True
    has_unknown_field_write: bool = True
    has_untyped_index_writes: bool = True
    mutated_user_types: frozenset[str] = frozenset()
    type_defs: dict[str, tuple[TypeDef, ...]] = field(default_factory=dict)
    type_aliases: dict[str, tuple[TypeAlias, ...]] = field(default_factory=dict)
    aliased_import_names: frozenset[str] = frozenset()
    pure_leaf_functions: frozenset[int] = frozenset()
    owned_growth: dict[int, CollectionGrowth] = field(default_factory=dict)
    # Every write in place changes only what its own variable holds, by the
    # copies that ``written_variables`` marked, so nothing else needs one.
    writes_change_one_variable: bool = False
    _type_reach_cache: dict[Type, bool] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _typedef_reach_cache: dict[str, bool] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    @classmethod
    def conservative(cls) -> CopyElisionPlan:
        """Return a plan that elides only provably copy-free scalars/refs/literals."""
        return cls()

    @classmethod
    def analyze(cls, programs: Iterable[Program]) -> CopyElisionPlan:
        """Analyze all *programs* compiled together into one output unit."""
        program_list = list(programs)
        type_defs_map: dict[str, list[TypeDef]] = {}
        type_aliases_map: dict[str, list[TypeAlias]] = {}
        aliased_import_names: set[str] = set()
        for program in program_list:
            for defn in program.definitions:
                if isinstance(defn, TypeDef):
                    type_defs_map.setdefault(defn.name, []).append(defn)
                elif isinstance(defn, TypeAlias):
                    type_aliases_map.setdefault(defn.name, []).append(defn)
                elif isinstance(defn, ImportStatement) and defn.items:
                    for import_item in defn.items:
                        if import_item.alias is not None:
                            aliased_import_names.add(import_item.alias)

        has_field_writes = False
        has_unknown_field_write = False
        has_untyped_index_writes = False
        mutated_user_types: set[str] = set()
        growth: dict[int, CollectionGrowth] = {}

        writes_change_one_variable = True

        get_fields = _public_ast_field_names
        prim_types = (str, int, float, bool, bytes, type(None))
        for defn in (defn for program in program_list for defn in program.definitions):
            if isinstance(defn, FunctionDef) and defn.is_extern:
                # Host FFI functions could mutate a passed Python/JS container.
                has_field_writes = True
                has_unknown_field_write = True
                has_untyped_index_writes = True
            field_writes: list[FieldAssignStatement] = []
            stack: list[Any] = [defn]
            while stack:
                node = stack.pop()
                ntype = type(node)
                if ntype in prim_types:
                    continue
                if ntype is list or ntype is tuple:
                    stack.extend(node)
                    continue
                if ntype is dict:
                    stack.extend(node.values())
                    continue
                if ntype is FunctionDef:
                    growth.update(owned_growth(node))
                elif ntype is FieldAssignStatement:
                    has_field_writes = True
                    field_writes.append(node)
                    target_type = getattr(node.target, "_resolved_type", None)
                    if isinstance(target_type, UserType):
                        mutated_user_types.add(target_type.name)
                    else:
                        has_unknown_field_write = True
                elif ntype is IndexAssignStatement:
                    target_type = getattr(node.target, "_resolved_type", None)
                    if not isinstance(
                        target_type, (ArrayType, VecType, MutableMapType)
                    ):
                        has_untyped_index_writes = True
                        writes_change_one_variable = False

                field_names = get_fields(ntype)
                if field_names:
                    for fname in field_names:
                        child = getattr(node, fname)
                        if child is not None and type(child) not in prim_types:
                            stack.append(child)
            if field_writes and not mark_reads(defn, field_writes):
                writes_change_one_variable = False

        plan = cls(
            has_field_writes=has_field_writes,
            has_unknown_field_write=has_unknown_field_write,
            has_untyped_index_writes=has_untyped_index_writes,
            mutated_user_types=frozenset(mutated_user_types),
            type_defs={k: tuple(v) for k, v in type_defs_map.items()},
            type_aliases={k: tuple(v) for k, v in type_aliases_map.items()},
            aliased_import_names=frozenset(aliased_import_names),
            pure_leaf_functions=frozenset(),
            owned_growth=growth,
            writes_change_one_variable=writes_change_one_variable,
        )
        if writes_change_one_variable:
            return plan

        pure_leaves: set[int] = set()
        for program in program_list:
            for defn in program.definitions:
                if isinstance(defn, FunctionDef) and _is_pure_leaf_function(defn, plan):
                    pure_leaves.add(id(defn))

        return replace(plan, pure_leaf_functions=frozenset(pure_leaves))

    def in_place_growth(self, stmt: AssignStatement) -> CollectionGrowth | None:
        """What *stmt* adds to a collection that it can change in place.

        A private one still needs its usual snapshot for mutable records.
        """
        growth = self.owned_growth.get(id(stmt))
        if growth is None or self.needs_copy(stmt.value, mutable_binding=True):
            return None
        return growth

    @property
    def has_any_value_writes(self) -> bool:
        """Whether any value-typed container can be mutated in this unit."""
        return self.has_field_writes or self.has_untyped_index_writes

    def _typedef_body_may_reach_mutation(
        self,
        name: str,
        arg_count: int,
        visited: frozenset[str],
        seen_defs: set[str] | None,
    ) -> bool:
        defns = self.type_defs.get(name)
        if not defns:
            return True
        for defn in defns:
            if defn.type_params and arg_count != len(defn.type_params):
                return True
        cached = self._typedef_reach_cache.get(name)
        if cached is not None:
            return cached
        # Search each definition at most once per query, even when both
        # branches of a diamond loop back to an ancestor. A repeated node
        # adds no new paths, but its final answer may still depend on a
        # later field of an ancestor.
        root = seen_defs is None
        if seen_defs is None:
            seen_defs = set()
        if name in seen_defs:
            return False
        seen_defs.add(name)
        for defn in defns:
            param_set = frozenset(defn.type_params)
            for variant in defn.variants:
                for _fname, field_annot in variant.fields:
                    if self.annotation_may_reach_mutation(
                        field_annot,
                        _type_params=param_set,
                        _visited=visited,
                        _seen_defs=seen_defs,
                    ):
                        self._typedef_reach_cache[name] = True
                        return True
        if root:
            # Only a completed negative search proves that every visited
            # definition is safe. A positive search caches its proof path only.
            for checked in seen_defs:
                self._typedef_reach_cache[checked] = False
        return False

    def type_may_reach_mutation(
        self,
        type_: Type,
        *,
        _visited: frozenset[str] = frozenset(),
        _seen_defs: set[str] | None = None,
    ) -> bool:
        """Return True if a value of *type_* may contain a mutated value container."""
        if not self.has_any_value_writes:
            return False
        if isinstance(type_, _COPY_FREE_TYPES):
            return False
        if isinstance(type_, (AnyType, TypeVar, TypeParam)):
            return True
        if not _visited and _seen_defs is None:
            cached = self._type_reach_cache.get(type_)
            if cached is not None:
                return cached
        result = self._type_may_reach_mutation_uncached(type_, _visited, _seen_defs)
        if not _visited and _seen_defs is None:
            self._type_reach_cache[type_] = result
        return result

    def _type_may_reach_mutation_uncached(
        self,
        type_: Type,
        _visited: frozenset[str],
        _seen_defs: set[str] | None,
    ) -> bool:
        if isinstance(type_, ListType):
            return self.has_untyped_index_writes or self.type_may_reach_mutation(
                type_.element_type, _visited=_visited, _seen_defs=_seen_defs
            )
        if isinstance(type_, MapType):
            return (
                self.has_untyped_index_writes
                or self.type_may_reach_mutation(
                    type_.key_type, _visited=_visited, _seen_defs=_seen_defs
                )
                or self.type_may_reach_mutation(
                    type_.value_type, _visited=_visited, _seen_defs=_seen_defs
                )
            )
        if isinstance(type_, TupleType):
            return any(
                self.type_may_reach_mutation(
                    elem, _visited=_visited, _seen_defs=_seen_defs
                )
                for elem in type_.element_types
            )
        if isinstance(type_, OptionType):
            return self.has_unknown_field_write or self.type_may_reach_mutation(
                type_.value_type, _visited=_visited, _seen_defs=_seen_defs
            )
        if isinstance(type_, ResultType):
            return (
                self.has_unknown_field_write
                or self.type_may_reach_mutation(
                    type_.ok_type, _visited=_visited, _seen_defs=_seen_defs
                )
                or self.type_may_reach_mutation(
                    type_.err_type, _visited=_visited, _seen_defs=_seen_defs
                )
            )
        if isinstance(type_, UserType):
            if self.has_unknown_field_write:
                return True
            if type_.name in self.mutated_user_types:
                return True
            if any(
                self.type_may_reach_mutation(
                    arg, _visited=_visited, _seen_defs=_seen_defs
                )
                for arg in type_.type_args
            ):
                return True
            return self._typedef_body_may_reach_mutation(
                type_.name, len(type_.type_args), _visited, _seen_defs
            )
        return True

    def annotation_may_reach_mutation(
        self,
        annot: object,
        *,
        _type_params: frozenset[str] = frozenset(),
        _visited: frozenset[str] = frozenset(),
        _seen_defs: set[str] | None = None,
    ) -> bool:
        """Return True if an AST type annotation may hold a mutated value container."""
        if not self.has_any_value_writes:
            return False
        if isinstance(annot, Type):
            return self.type_may_reach_mutation(
                annot, _visited=_visited, _seen_defs=_seen_defs
            )
        if isinstance(annot, FunctionType):
            return False
        if not isinstance(annot, SimpleType):
            return True
        name = annot.name
        if name in _type_params and not annot.type_params:
            # Generic type parameters are checked at the instantiation's type_args.
            return False
        if name in _COPY_FREE_TYPE_NAMES:
            return False
        if name in self.aliased_import_names:
            # An import alias can bind a local name to a mutated type defined
            # under a different name in another module.
            return True
        if name in self.type_aliases:
            if name in _visited:
                return True
            next_visited = _visited | {name}
            for alias in self.type_aliases[name]:
                if alias.type_params and len(annot.type_params) != len(
                    alias.type_params
                ):
                    return True
                if self.annotation_may_reach_mutation(
                    alias.target_type,
                    _type_params=frozenset(alias.type_params),
                    _visited=next_visited,
                    _seen_defs=_seen_defs,
                ):
                    return True
                if any(
                    self.annotation_may_reach_mutation(
                        arg,
                        _type_params=_type_params,
                        _visited=next_visited,
                        _seen_defs=_seen_defs,
                    )
                    for arg in annot.type_params
                ):
                    return True
            if name not in self.type_defs and name not in self.mutated_user_types:
                return False
        if name == "List":
            if self.has_untyped_index_writes or len(annot.type_params) != 1:
                return True
            return self.annotation_may_reach_mutation(
                annot.type_params[0],
                _type_params=_type_params,
                _visited=_visited,
                _seen_defs=_seen_defs,
            )
        if name == "Map":
            if self.has_untyped_index_writes or len(annot.type_params) != 2:
                return True
            return any(
                self.annotation_may_reach_mutation(
                    arg,
                    _type_params=_type_params,
                    _visited=_visited,
                    _seen_defs=_seen_defs,
                )
                for arg in annot.type_params
            )
        if name == "Tuple":
            if not annot.type_params:
                return True
            return any(
                self.annotation_may_reach_mutation(
                    arg,
                    _type_params=_type_params,
                    _visited=_visited,
                    _seen_defs=_seen_defs,
                )
                for arg in annot.type_params
            )
        if name in ("Option", "Result"):
            if self.has_unknown_field_write or not annot.type_params:
                return True
            return any(
                self.annotation_may_reach_mutation(
                    arg,
                    _type_params=_type_params,
                    _visited=_visited,
                    _seen_defs=_seen_defs,
                )
                for arg in annot.type_params
            )
        if self.has_unknown_field_write or name in self.mutated_user_types:
            return True
        if any(
            self.annotation_may_reach_mutation(
                arg,
                _type_params=_type_params,
                _visited=_visited,
                _seen_defs=_seen_defs,
            )
            for arg in annot.type_params
        ):
            return True
        return self._typedef_body_may_reach_mutation(
            name, len(annot.type_params), _visited, _seen_defs
        )

    def is_fresh_alias_free(self, expr: Expression) -> bool:
        """Return True when *expr* produces a value sharing no mutable alias."""
        if isinstance(
            expr,
            (
                IntegerLiteral,
                FloatLiteral,
                StringLiteral,
                BooleanLiteral,
                FStringExpr,
                TypeIdentifier,
            ),
        ):
            return True

        resolved_type = getattr(expr, "_resolved_type", None)
        if isinstance(resolved_type, Type) and not self.type_may_reach_mutation(
            resolved_type
        ):
            return True

        if isinstance(expr, ListLiteral):
            return all(self.is_fresh_alias_free(elem) for elem in expr.elements)
        if isinstance(expr, MapLiteral):
            return all(
                self.is_fresh_alias_free(entry.key)
                and self.is_fresh_alias_free(entry.value)
                for entry in expr.entries
            )
        if isinstance(expr, ListComprehension):
            return self.is_fresh_alias_free(expr.element_expr)
        if isinstance(expr, ConstructorCall):
            if expr.argument_order is not None and -1 in expr.argument_order:
                return False
            return all(self.is_fresh_alias_free(arg) for arg in expr.arguments)
        if isinstance(expr, TupleExpr):
            return all(self.is_fresh_alias_free(elem) for elem in expr.elements)
        return False

    def needs_copy(
        self,
        expr: Expression | None,
        type_annot: object = None,
        *,
        in_pure_leaf: bool = False,
        mutable_binding: bool = False,
    ) -> bool:
        """Return True if a runtime deepcopy is required for *expr*."""
        if self.writes_change_one_variable or not self.has_any_value_writes:
            return False
        if in_pure_leaf and not mutable_binding:
            return False
        resolved_type = (
            getattr(expr, "_resolved_type", None) if expr is not None else None
        )
        if isinstance(resolved_type, Type):
            if not self.type_may_reach_mutation(resolved_type):
                return False
            if expr is not None and self.is_fresh_alias_free(expr):
                return False
            return not (
                isinstance(resolved_type, (AnyType, TypeVar, TypeParam))
                and type_annot is not None
                and not self.annotation_may_reach_mutation(type_annot)
            )
        if type_annot is not None and not self.annotation_may_reach_mutation(
            type_annot
        ):
            return False
        return not (expr is not None and self.is_fresh_alias_free(expr))


_IMPURE_LEAF_NODE_TYPES: frozenset[type] = frozenset(
    {
        FieldAssignStatement,
        IndexAssignStatement,
        LambdaExpr,
        FunctionCall,
        Pipeline,
        AwaitExpr,
    }
)


def _is_pure_leaf_function(defn: FunctionDef, plan: CopyElisionPlan) -> bool:
    """Return True when *defn* performs no writes, calls, lambdas, or awaits,
    and its return type cannot reach any mutated value container."""
    if defn.is_extern or defn.is_async:
        return False
    resolved_ret = defn.__dict__.get("_resolved_return_type")
    if isinstance(resolved_ret, Type):
        if plan.type_may_reach_mutation(resolved_ret):
            return False
    elif isinstance(defn.return_type, TypeAnnotation):
        if plan.annotation_may_reach_mutation(defn.return_type):
            return False
    else:
        return False

    get_fields = _public_ast_field_names
    prim_types = (str, int, float, bool, bytes, type(None))
    impure = _IMPURE_LEAF_NODE_TYPES
    stack: list[Any] = list(defn.body)
    while stack:
        node = stack.pop()
        ntype = type(node)
        if ntype in prim_types:
            continue
        if ntype is list or ntype is tuple:
            stack.extend(node)
            continue
        if ntype is dict:
            stack.extend(node.values())
            continue
        if ntype in impure:
            return False
        field_names = get_fields(ntype)
        if field_names:
            for fname in field_names:
                child = getattr(node, fname)
                if child is not None and type(child) not in prim_types:
                    stack.append(child)
    return True
