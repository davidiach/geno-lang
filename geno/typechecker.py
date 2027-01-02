"""
Geno Type Checker
=====================

Static type checking for Geno programs.
Verifies type annotations and catches type errors before runtime.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import heapq
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from itertools import chain, cycle, repeat, zip_longest
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Literal,
    Mapping,
    NamedTuple,
    Sequence,
    Union,
    cast,
)

if TYPE_CHECKING:
    from .target_profile import TargetProfile

from .ast_nodes import (  # Types; Expressions; Patterns; Statements; Definitions; Program; Visitor
    FORMAT_OPERATOR,
    SLICE_OPERATOR,
    AssertStatement,
    AssignStatement,
    AwaitExpr,
    BinaryOp,
    BooleanLiteral,
    BreakStatement,
    CallArg,
    ConstructorCall,
    ConstructorPattern,
    ContinueStatement,
    ExampleClause,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FieldAssignStatement,
    FloatLiteral,
    ForStatement,
    FStringExpr,
    FunctionCall,
    FunctionDef,
    FunctionType,
    Identifier,
    IfStatement,
    ImplDef,
    ImportItem,
    ImportStatement,
    IndexAccess,
    IndexAssignStatement,
    InferredType,
    IntegerLiteral,
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListLiteral,
    ListPattern,
    LiteralPattern,
    MapLiteral,
    MatchArm,
    MatchExpr,
    MatchStatement,
    ModuleConstant,
    Parameter,
    Pattern,
    PatternDestructureStatement,
    Pipeline,
    PipelineStage,
    PlaceholderExpr,
    Program,
    PropagateExpr,
    RestPattern,
    ReturnStatement,
    SimpleType,
    Statement,
    StringLiteral,
    TestBlock,
    TraitDef,
    TraitMethodSig,
    TupleDestructureStatement,
    TupleExpr,
    TuplePattern,
    TypeAlias,
    TypeAnnotation,
    TypeDef,
    TypedHole,
    TypeIdentifier,
    UnaryOp,
    UnreachableArm,
    UnusedValue,
    VariablePattern,
    VarStatement,
    WhileStatement,
    WildcardPattern,
    WithExpr,
    else_if_chain,
    slice_bounds,
)
from .builtin_registry import MUTATED_ARGUMENTS, VALID_EFFECTS, source_builtin_specs
from .constructor_args import constructor_argument_order
from .diagnostics import ErrorCode, Fix, TextEdit, insert_fix, replace_fix
from .entrypoint import find_entrypoint_main
from .execution_limits import check_front_end_deadline
from .exhaustiveness import ExhaustivenessMixin
from .extern import ExternCodec, ExternShapeBuilder, ExternTypeError
from .float_promotion import Variants, float_shape, promotion_shape
from .foreign_names import (
    FOREIGN_OPERATION_HINTS,
    FUNCTION_HINTS,
    KNOWN_OPERATIONS,
    VAGUE_FUNCTION_NAMES,
    changed_result,
    method_hint,
)
from .format_spec import FormatSpecError, parse_format_spec, value_kind
from .json_shape import (
    JsonTypeError,
    build_codec,
    rename_wire_name,
    validate_type_json_mapping,
)
from .manifest import VALID_EXAMPLE_POLICIES, module_example_policy
from .misspellings import likely_typo as _likely_typo
from .misspellings import misspelled_keyword
from .misspellings import transposition_distance as _transposition_distance
from .mutation_ownership import (
    function_owned_names,
    is_fresh_expression,
    lambda_owned_names,
    mutated_argument,
    mutated_stage_argument,
)
from .parser_patterns import pattern_bound_names, repeated_pattern_bindings
from .project_graph import (
    describe_module,
    explain_unknown_module,
    module_display_name,
)
from .stdlib_scope import binds_unqualified
from .tail_calls import _children, _walk
from .tokens import SourceLocation
from .typechecker_calls import CallParameterInfo, resolve_call_parameter_info
from .types import (
    _SIMPLE_LEAF_TYPES,
    BUILTIN_BOUNDS,
    MAX_TYPE_LEVELS,
    MAX_TYPE_PARTS,
    AnyType,
    ArrayType,
    AsyncType,
    BoolType,
    BoundCall,
    BytesType,
    FloatType,
    FuncType,
    GenericInstance,
    GenericSignature,
    IntType,
    ListType,
    MapType,
    ModuleType,
    MutableMapType,
    NeverType,
    OptionType,
    ResultType,
    SetType,
    StringType,
    TupleType,
    Type,
    TypeDefInfo,
    TypeEnv,
    TypeError,
    TypeErrors,
    TypeParam,
    TypeVar,
    UnitType,
    UserType,
    VecType,
    close_bounds,
    map_type,
    type_children,
    type_facts,
)

_NON_TV_LEAF_TYPES = _SIMPLE_LEAF_TYPES | frozenset({AnyType, TypeParam})
_LEAF_EXPRS = frozenset(
    {
        Identifier,
        IntegerLiteral,
        FloatLiteral,
        StringLiteral,
        BooleanLiteral,
        TypeIdentifier,
    }
)

# What these make has parts that take the type the whole has in its place.
# (A tuple and a constructor call check theirs in the order of a call.)
_CONTEXT_EXPRS = frozenset(
    {ListLiteral, MapLiteral, ListComprehension, MatchExpr, LambdaExpr}
)

# What these make can settle on the type that the whole has in its place.
_MAKING_EXPRS = frozenset(
    {
        ListLiteral,
        MapLiteral,
        ListComprehension,
        MatchExpr,
        TupleExpr,
        ConstructorCall,
        FunctionCall,
    }
)

# What these make has parts that ``_made_from`` finds.
_GIVING_EXPRS = _CONTEXT_EXPRS | {TupleExpr, ConstructorCall}

# What these bind hides other names in the values they give.
_NAMING_EXPRS = (LambdaExpr, MatchExpr, ListComprehension)

_ANY_TYPE = AnyType()
_INT_TYPE = IntType()
_FLOAT_TYPE = FloatType()
_BOOL_TYPE = BoolType()
_STRING_TYPE = StringType()
_BYTES_TYPE = BytesType()
_UNIT_TYPE = UnitType()
_SELF_TYPE = UserType("Self")
_BUILTIN_SIMPLE_TYPES = {
    "Int": _INT_TYPE,
    "Float": _FLOAT_TYPE,
    "Bool": _BOOL_TYPE,
    "String": _STRING_TYPE,
    "Bytes": _BYTES_TYPE,
    "Unit": _UNIT_TYPE,
}
# Built-in algebraic types the checker registers before reading a program.
_BUILTIN_ADT_NAMES = frozenset(
    {
        "FileKind",
        "FileMetadata",
        "HttpRequest",
        "HttpResponse",
        "JsonValue",
        "Option",
        "ProcessResult",
        "Result",
    }
)
_PARAMETERIZED_BUILTIN_ARITY = {
    "List": 1,
    "Array": 1,
    "Option": 1,
    "Result": 2,
    "Map": 2,
    "MutableMap": 2,
    "Vec": 1,
    "Set": 1,
    "Async": 1,
}

_RESERVED_TYPE_NAMES = (
    frozenset(_BUILTIN_SIMPLE_TYPES)
    | frozenset(_PARAMETERIZED_BUILTIN_ARITY)
    | _BUILTIN_ADT_NAMES
    | {"Tuple"}
)
_NUMERIC_OPERATORS = frozenset({"+", "-", "*", "/", "%", "**", "&", "^", "<<", ">>"})
_COMPARISONS = frozenset({"==", "!=", "<", ">", "<=", ">="})

# Entrypoints a host calls without type arguments, so they cannot be generic.
_NON_GENERIC_ENTRYPOINTS = frozenset({"main", "init", "update", "render"})

# Builtins named `<prefix>_<method>` are methods of the receiver type the
# prefix names: `opt.map(f)` calls `option_map`, `v.push(x)` calls `vec_push`.
# `length` is the one size method on every collection (proposal 0010); these
# collections spell their builtin `size`.
_LENGTH_METHODS: dict[type, str] = {
    MapType: "map_size",
    MutableMapType: "mutable_map_size",
    SetType: "set_size",
}

# How many arguments a builtin that may omit some can be called with.
_OPTIONAL_ARGUMENT_COUNTS: dict[str, tuple[int, ...]] = {
    "range": (1, 2, 3),
    "sort": (1, 2),
}

_METHOD_PREFIXES: dict[type, str] = {
    IntType: "int",
    FloatType: "float",
    ListType: "list",
    OptionType: "option",
    ResultType: "result",
    MapType: "map",
    MutableMapType: "mutable_map",
    VecType: "vec",
    ArrayType: "array",
    SetType: "set",
    StringType: "string",
    BytesType: "bytes",
}


# =============================================================================
# Project import summaries
# =============================================================================


_FRESH_TYPE_VAR_PREFIX = "__fresh_"


def _is_fresh_placeholder(type_: Type) -> bool:
    return isinstance(type_, TypeVar) and type_.name.startswith(_FRESH_TYPE_VAR_PREFIX)


def _fill_fresh_placeholders(
    left: Type,
    right: Type,
    combine: Callable[[Type, Type], Type | None] | None = None,
) -> Type | None:
    """Combine two types that differ only where one has an inference placeholder.

    Where they differ otherwise, ``combine`` (when given) picks the common
    type of that pair, such as ``Float`` for ``Int`` and ``Float``; without
    it, or when it returns ``None``, the result is ``None``.
    """
    if left == right:
        return left
    if _is_fresh_placeholder(left):
        return right
    if _is_fresh_placeholder(right):
        return left
    structural = _fill_fresh_placeholder_fields(left, right, combine)
    if structural is not None:
        return structural
    return combine(left, right) if combine is not None else None


def _fill_fresh_placeholder_fields(
    left: Type,
    right: Type,
    combine: Callable[[Type, Type], Type | None] | None,
) -> Type | None:
    if type(left) is not type(right) or not dataclasses.is_dataclass(left):
        return None
    combined: dict[str, object] = {}
    for item in dataclasses.fields(left):
        left_value = getattr(left, item.name)
        right_value = getattr(right, item.name)
        if isinstance(left_value, Type) and isinstance(right_value, Type):
            merged = _fill_fresh_placeholders(left_value, right_value, combine)
            if merged is None:
                return None
            combined[item.name] = merged
        elif isinstance(left_value, tuple) and isinstance(right_value, tuple):
            if len(left_value) != len(right_value):
                return None
            parts: list[object] = []
            for left_part, right_part in zip(left_value, right_value):
                if isinstance(left_part, Type) and isinstance(right_part, Type):
                    merged_part = _fill_fresh_placeholders(
                        left_part, right_part, combine
                    )
                    if merged_part is None:
                        return None
                    parts.append(merged_part)
                elif left_part == right_part:
                    parts.append(left_part)
                else:
                    return None
            combined[item.name] = tuple(parts)
        elif left_value == right_value:
            combined[item.name] = left_value
        else:
            return None
    return dataclasses.replace(left, **combined)


def _ambiguous_type_names(*types: Type) -> set[str]:
    """The names that stand for user types of two modules within *types*."""
    scopes: dict[str, set[str]] = {}
    pending = list(types)
    while pending:
        part = pending.pop()
        if isinstance(part, UserType):
            scopes.setdefault(part.name, set()).add(part.definition_scope)
        parts = type_children(part)
        if parts is not None:
            pending.extend(parts[0])
    return {name for name, modules in scopes.items() if len(modules) > 1}


def _name_modules(type_: Type, names: set[str]) -> Type:
    """``type_`` with its module written after each user type in *names*."""
    named = map_type(type_, lambda part: _name_modules(part, names))
    if not isinstance(type_, UserType) or type_.name not in names:
        return named
    module = type_.definition_scope.rpartition(".")[0]
    return UserType(f"{named} of {describe_module(module) if module else 'this file'}")


_DECLARED = "declared type {}, but the value has type {}"


def _mismatch(
    expected: Type | None, actual: Type, wording: str = "expected {}, got {}"
) -> str:
    """Name the two types of a mismatch so that they read as different types.

    Two modules can each have a type `Item`: those are named with their module.
    """
    if expected is not None and (names := _ambiguous_type_names(expected, actual)):
        expected = _name_modules(expected, names)
        actual = _name_modules(actual, names)
    return wording.format(expected, actual)


def _annotation_example(keyword: str, name: str, inferred: Type) -> str:
    """``, as in var v: Vec[Int] = ...`` for a value whose elements are unknown.

    Each unknown part of ``inferred`` is shown as Int: the example shows where
    the annotation goes, not which element type the program needs.
    """
    text = str(inferred)
    example = re.sub(r"\b(?:[A-Z]|_|__\w+)\b", "Int", text)
    if example == text or "Int" not in example:
        return ""
    return f", as in {keyword} {name}: {example} = ..."


def _is_numeric(type_: Type) -> bool:
    """Int, Float, or a type parameter bounded by `Num`."""
    if isinstance(type_, (IntType, FloatType)):
        return True
    return isinstance(type_, TypeParam) and type_.has_bound("Num")


def _unbounded_params(*types: Type) -> list[TypeParam]:
    return [t for t in types if isinstance(t, TypeParam)]


def _numeric_bound_hint(left: Type, right: Type) -> str:
    params = [p for p in _unbounded_params(left, right) if not p.has_bound("Num")]
    if not params:
        return ""
    return f". Declare a numeric bound to use arithmetic: [{params[0].name}: Num]"


def _repetition_hint(left: Type, right: Type) -> str:
    """What to write for ``"-" * 30`` or ``[0] * n`` (Python), or ''."""
    operands = (type(left), type(right))
    if IntType not in operands:
        return ""
    if StringType in operands:
        return ". To repeat a string, write s.repeat(n)"
    if ListType in operands:
        return ". To fill a list, write [value for i in range(n)]"
    return ""


def _ordering_bound_hint(left: Type, right: Type) -> str:
    params = [p for p in _unbounded_params(left, right) if not p.has_bound("Ord")]
    if not params:
        return ""
    return f". Declare an ordering bound to compare: [{params[0].name}: Ord]"


def _literal_key(expr: Expression) -> object | None:
    """A literal map key as a comparable value, or None for computed keys."""
    if isinstance(expr, (StringLiteral, IntegerLiteral, BooleanLiteral)):
        return (type(expr).__name__, expr.value)
    return None


def _render_literal_key(key: object) -> str:
    _kind, value = cast(tuple[str, object], key)
    return f'"{value}"' if isinstance(value, str) else str(value).lower()


def _bound_hint(bound: str, type_: Type) -> str:
    """Explain which types meet *bound*, for an unsatisfied-bound error."""
    if isinstance(type_, TypeParam):
        return f"; declare it on the caller's own parameter: [{type_.name}: {bound}]"
    if bound == "Num":
        return "; only Int and Float are numbers"
    if bound == "Ord":
        return "; only Int, Float and String are ordered"
    if bound == "Hash":
        return "; lists, arrays, vectors, sets, maps and functions cannot be hashed"
    return f"; add `impl {bound} for {type_}`" if isinstance(type_, UserType) else ""


@dataclass(frozen=True)
class _ModuleImportSummary:
    """Compact import-facing view of a checked module."""

    imports: tuple[ImportStatement, ...]
    type_aliases: dict[str, tuple[list[str], Type]]
    type_defs: dict[str, TypeDefInfo]
    type_def_locations: dict[str, SourceLocation]
    functions: dict[str, FuncType]
    func_param_names: dict[str, list[str]]
    func_default_counts: dict[str, int]
    module_symbols: dict[str, Type]
    module_param_names: dict[str, list[str]]
    module_default_counts: dict[str, int]
    # The module defining each exported function, and its name there.
    function_origins: dict[str, tuple[str, str]] = dataclasses.field(
        default_factory=dict
    )
    # The exported generic functions, recorded with no defining module; the
    # importer fills that in when it applies the summary.
    generic_functions: dict[str, GenericSignature] = dataclasses.field(
        default_factory=dict
    )
    private_names: frozenset[str] = frozenset()
    # Maps an exported (possibly aliased) constructor name -> (type_name, orig_variant, type_info)
    # for constructors re-exported individually or under an alias.
    reexported_constructors: dict[str, tuple[str, str, TypeDefInfo]] = (
        dataclasses.field(default_factory=dict)
    )
    # Exported function names that `export import`s define differently -> the
    # modules they come from, each with the function's name there. The other
    # tables hold one of the functions.
    ambiguous_functions: dict[str, tuple[tuple[str, str], ...]] = dataclasses.field(
        default_factory=dict
    )
    # The types of each trait's methods, which name the implementing type Self,
    # and of each impl's, with their effects, by (trait, type name, type scope).
    traits: dict[str, dict[str, FuncType]] = dataclasses.field(default_factory=dict)
    impls: dict[tuple[str, str, str], dict[str, FuncType]] = dataclasses.field(
        default_factory=dict
    )


@dataclass(frozen=True)
class _ConstructorBinding:
    """What a constructor name means in the module being checked."""

    owner: TypeDefInfo
    # Its name in *owner*, which differs when an import renamed it.
    name: str
    # Whether the definition or import of *owner* brought it in, rather than
    # an import of the constructor alone.
    with_type: bool = True


def _same_type_def(left: TypeDefInfo, right: TypeDefInfo) -> bool:
    """Whether two entries describe one definition, not just one name."""
    return (left.json_constructor_scope, left.name) == (
        right.json_constructor_scope,
        right.name,
    )


def _is_prompt_type(info: TypeDefInfo) -> bool:
    """Whether *info* was defined at the REPL prompt, which is in no module."""
    return info.json_constructor_scope == f".{info.name}"


# Proposal 0019: where a write's root binding lives, relative to the unit
# (function or lambda body) that contains the write.
_WriteLocality = Literal["unit-local", "captured", "unresolved"]

# Containers with value semantics (spec 3.2.1): writing into one writes back
# into the binding's own copy. Every other type on a write path, an unknown one
# included, counts as a reference.
_VALUE_CONTAINER_TYPES = (UserType, ListType, MapType, TupleType)


@dataclass(frozen=True)
class _WriteClassification:
    """The facts masking rules L2 and L3 of proposal 0019 read for one write.

    The statement checks record it while they type-check the write, so effect
    inference never type-checks a write target. *root* is the binding the
    target chain starts from (None when it does not start at a name) and
    *locality* where that binding lives relative to the writing unit. For an
    index or field write, *root_is_reference* says whether the root's own
    value ``c0`` is a reference collection (or of unknown type), and
    *later_hops_are_values* whether every later container ``c1 ... ck`` the
    write steps into has a value type. A mutating builtin's call or pipeline
    stage is classified as an index write into its collection argument.
    """

    root: str | None
    locality: _WriteLocality
    root_is_reference: bool = False
    later_hops_are_values: bool = True


def _write_containers(target: Expression) -> list[Expression] | None:
    """The containers ``c0 ... ck`` of a write into *target* (``ck``), root first.

    None when the chain of field accesses and index reads does not start at
    an identifier.
    """
    chain: list[Expression] = []
    node = target
    while isinstance(node, (FieldAccess, IndexAccess)):
        chain.append(node)
        node = node.target
    if not isinstance(node, Identifier):
        return None
    chain.append(node)
    chain.reverse()
    return chain


def _let_bound_lambdas(defn: FunctionDef) -> dict[str, LambdaExpr]:
    """The lambdas *defn* binds with ``let``, by name, nested ones included.

    A name bound more than once, by any construct (a parameter, ``var``, a
    loop or comprehension variable, a destructure or a pattern), is left out:
    a call of it does not say which binding it reaches.
    """
    found: dict[str, LambdaExpr] = {}
    ambiguous: set[str] = {param.name for param in defn.params}
    stack: list[Any] = list(defn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (list, tuple)):
            stack.extend(node)
            continue
        if not dataclasses.is_dataclass(node) or isinstance(node, type):
            continue
        if isinstance(node, LetStatement) and isinstance(node.value, LambdaExpr):
            if node.name in found:
                ambiguous.add(node.name)
            found[node.name] = node.value
        elif isinstance(node, (LetStatement, VarStatement)):
            ambiguous.add(node.name)
        elif isinstance(node, LambdaExpr):
            ambiguous.update(param.name for param in node.params)
        elif isinstance(node, (ForStatement, ListComprehension)):
            ambiguous.add(node.variable)
        elif isinstance(node, TupleDestructureStatement):
            ambiguous.update(node.names)
        elif isinstance(node, Pattern):
            ambiguous.update(pattern_bound_names(node))
        for field_name, value in vars(node).items():
            if not field_name.startswith("_") and field_name != "location":
                stack.append(value)
    return {name: lam for name, lam in found.items() if name not in ambiguous}


@dataclass(frozen=True)
class _CallTarget:
    """What a method call or an overloaded free call calls (spec 7.5.1).

    The program can have a function of a builtin's name, so *builtin* says
    which of the two is meant.
    """

    name: str
    builtin: bool


class _GenericCall(NamedTuple):
    """A call of a generic function or builtin, and the types it was checked at.

    *slots* are its arguments, each with its parameter's type, and *subs* what
    they make of the type variables.
    """

    function_type: FuncType
    slots: Sequence[tuple[Expression | None, Type]]
    subs: dict[str, Type]


@dataclass(frozen=True)
class _EffectSite:
    """A site that charges an effect: what it does, where, and through what.

    *inner* is the cause inside a local closure the site calls, if any.
    """

    location: SourceLocation
    description: str
    inner: str = ""

    def __str__(self) -> str:
        where = f"{self.description} at {self.location.line}:{self.location.column}"
        return f"{where} ({self.inner})" if self.inner else where


def _first_effect_causes(
    origins: Mapping[str, list[_EffectSite]],
    effects: Iterable[str],
) -> list[tuple[str, str]]:
    """Per effect, in name order, its earliest recorded site, described."""
    causes: list[tuple[str, str]] = []
    for effect in sorted(effects):
        sites = origins.get(effect)
        if sites:
            first = min(
                sites, key=lambda site: (site.location.line, site.location.column)
            )
            causes.append((effect, str(first)))
    return causes


def _branches(stmt: Statement) -> list[list[Statement]]:
    """The bodies of an ``if`` or ``match``, one of which runs."""
    if isinstance(stmt, IfStatement):
        chain = else_if_chain(stmt)
        return [*(link.then_body for link in chain), chain[-1].else_body]
    if isinstance(stmt, MatchStatement):
        return [arm.body for arm in stmt.arms]
    return []


def _block_returns(statements: list[Statement]) -> Iterator[ReturnStatement]:
    """Yield the returns of a statement block, not those of nested lambdas."""
    for stmt in statements:
        if isinstance(stmt, ReturnStatement):
            yield stmt
        elif isinstance(stmt, IfStatement):
            chain = else_if_chain(stmt)
            for link in chain:
                yield from _block_returns(link.then_body)
            yield from _block_returns(chain[-1].else_body)
        elif isinstance(stmt, (WhileStatement, ForStatement)):
            yield from _block_returns(stmt.body)
        elif isinstance(stmt, MatchStatement):
            for arm in stmt.arms:
                yield from _block_returns(arm.body)


def _made_from(expr: Expression) -> Sequence[Expression]:
    """The expressions that give the parts of the value *expr* makes.

    They are the elements of a literal, a constructor's arguments, and what a
    branch, a lambda or a comprehension gives.
    """
    if isinstance(expr, (ListLiteral, TupleExpr)):
        return expr.elements
    if isinstance(expr, ConstructorCall):
        return expr.arguments
    if isinstance(expr, MapLiteral):
        return [part for entry in expr.entries for part in (entry.key, entry.value)]
    if isinstance(expr, ListComprehension):
        return [expr.element_expr]
    if isinstance(expr, MatchExpr):
        returned = _block_returns([stmt for arm in expr.arms for stmt in arm.body])
        return [stmt.value for stmt in returned]
    if isinstance(expr, LambdaExpr):
        if expr.body is not None:
            return [expr.body]
        return [stmt.value for stmt in _block_returns(expr.block_body or [])]
    return ()


def _same_source(left: object, right: object) -> bool:
    """Whether two pieces of syntax are written alike."""
    if type(left) is not type(right):
        return False
    if isinstance(left, (list, tuple)) or dataclasses.is_dataclass(left):
        parts, others = list(_children(left)), list(_children(right))
        return len(parts) == len(others) and all(map(_same_source, parts, others))
    return isinstance(left, SourceLocation) or left == right


def _mentions(root: object, name: str) -> int:
    """How often the code in ``root`` reads or assigns the variable ``name``."""
    return sum(
        node.target == name
        if isinstance(node, AssignStatement)
        else isinstance(node, Identifier) and node.name == name
        for node in _walk(root)
    )


def _block_holding(root: object, stmt: Statement) -> list[Statement]:
    """The statements from ``stmt`` to the end of the block that it is in."""
    for node in _walk(root):
        if isinstance(node, list):
            for index, item in enumerate(node):
                if item is stmt:
                    return node[index:]
    return [stmt]


@dataclass(frozen=True)
class _BuiltinCheckerState:
    """Reusable builtin state for newly constructed type checkers."""

    type_defs: dict[str, TypeDefInfo]
    builtin_types: dict[str, tuple[FuncType, tuple[str, ...]]]
    global_env_bindings: dict[str, Type]
    func_param_names: dict[str, tuple[str, ...]]


_DEFAULT_BUILTIN_CHECKER_STATE: _BuiltinCheckerState | None = None


def _clone_type_def_info(info: TypeDefInfo) -> TypeDefInfo:
    """Return an isolated copy of a TypeDefInfo entry."""
    return TypeDefInfo(
        name=info.name,
        type_params=list(info.type_params),
        variants={
            variant_name: list(fields) for variant_name, fields in info.variants.items()
        },
        invariant_params=frozenset(info.invariant_params),
        json_constructor_scope=info.json_constructor_scope,
    )


# =============================================================================
# Suggestion helpers
# =============================================================================


def _levenshtein(a: str, b: str) -> int:
    """Compute the Levenshtein edit distance between two strings."""
    if len(a) < len(b):
        return _levenshtein(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            curr.append(min(prev[j + 1] + 1, curr[j] + 1, prev[j] + (ca != cb)))
        prev = curr
    return prev[-1]


_STDLIB_FUNCTION_MODULES: dict[str, dict[str, FunctionDef]] | None = None


def _closest_name(
    name: str, candidates: Iterable[str], max_dist: int = 2
) -> str | None:
    """The candidate nearest ``name`` by edit distance, if one is close enough.

    Swapping two adjacent letters counts as one edit, so ``lenght`` is
    nearest ``length`` rather than ``height``. A name of up to five letters
    allows one edit: `minus` is not a near miss of `min`, nor `rand` of `add`.
    Of two equally near names the first in the alphabet wins: the candidates
    are often a set, whose order differs between runs.
    """
    max_dist = min(max_dist, 1 if len(name) < 6 else 2)
    best, best_dist = None, max_dist + 1
    letters = Counter(name)
    for c in candidates:
        # Each edit changes the length, and how often a letter occurs, by one.
        if (
            abs(len(c) - len(name)) > max_dist
            or (letters - Counter(c)).total() > max_dist
        ):
            continue
        d = _transposition_distance(name, c)
        if d < best_dist or (d == best_dist and best is not None and c < best):
            best, best_dist = c, d
    if best is not None and best_dist <= max_dist:
        return best
    return None


def _suggest_name(name: str, candidates: Iterable[str], max_dist: int = 2) -> str:
    """Return ' Did you mean: X?' suffix if a close match exists, else ''."""
    best = _closest_name(name, candidates, max_dist)
    return f" Did you mean '{best}'?" if best is not None else ""


# Other languages' names for an operation Geno spells differently, with the
# same arguments: the fix for using the foreign name. Where the Geno name
# depends on the receiver, the first one the receiver has is used.
_FOREIGN_NAMES: dict[str, tuple[str, ...]] = {
    "padStart": ("pad_left",),
    "padEnd": ("pad_right",),
    "pad_start": ("pad_left",),
    "pad_end": ("pad_right",),
    "ljust": ("pad_right",),
    "rjust": ("pad_left",),
    "isPresent": ("is_some",),
    "is_present": ("is_some",),
    "isDefined": ("is_some",),
    "get": ("unwrap",),
    "orElse": ("unwrap_or",),
    "getOrElse": ("unwrap_or",),
    "toInt": ("parse_int",),
    "toFloat": ("parse_float",),
    "len": ("length",),
    "size": ("length",),
    "str": ("to_string",),
    "to_str": ("to_string",),
    "toString": ("to_string",),
    "int_to_string": ("to_string",),
    "float_to_string": ("to_string",),
    "bool_to_string": ("to_string",),
    "int_to_str": ("to_string",),
    "string_of_int": ("to_string",),
    "string_of_float": ("to_string",),
    "string_of_bool": ("to_string",),
    "string_to_int": ("parse_int",),
    "str_to_int": ("parse_int",),
    "int_of_string": ("parse_int",),
    "parseInt": ("parse_int",),
    "string_to_float": ("parse_float",),
    "float_of_string": ("parse_float",),
    "parseFloat": ("parse_float",),
    "float_of_int": ("int_to_float",),
    "int_of_float": ("float_to_int",),
    "upper": ("to_upper",),
    "toUpperCase": ("to_upper",),
    "toUpper": ("to_upper",),
    "to_uppercase": ("to_upper",),
    "uppercase": ("to_upper",),
    "lower": ("to_lower",),
    "toLowerCase": ("to_lower",),
    "toLower": ("to_lower",),
    "to_lowercase": ("to_lower",),
    "lowercase": ("to_lower",),
    "strip": ("trim",),
    "lstrip": ("trim_start",),
    "rstrip": ("trim_end",),
    "trimStart": ("trim_start",),
    "trimEnd": ("trim_end",),
    "ltrim": ("trim_start",),
    "rtrim": ("trim_end",),
    "trimLeft": ("trim_start",),
    "trimRight": ("trim_end",),
    "trim_left": ("trim_start",),
    "trim_right": ("trim_end",),
    "startswith": ("starts_with",),
    "startsWith": ("starts_with",),
    "endswith": ("ends_with",),
    "endsWith": ("ends_with",),
    "isdigit": ("is_digit",),
    "isalpha": ("is_alpha",),
    "is_alphabetic": ("is_alpha",),
    "isalnum": ("is_alphanumeric",),
    "is_alnum": ("is_alphanumeric",),
    "isspace": ("is_whitespace",),
    "is_space": ("is_whitespace",),
    "isupper": ("is_upper",),
    "islower": ("is_lower",),
    "splitlines": ("lines",),
    "split_lines": ("lines",),
    "split_whitespace": ("words",),
    "chars": ("to_chars",),
    "char_list": ("to_chars",),
    "toCharArray": ("to_chars",),
    "ord": ("char_code",),
    "chr": ("from_char_code",),
    "to_char": ("from_char_code",),
    "sorted": ("sort",),
    "reversed": ("reverse",),
    "rev": ("reverse",),
    "skip": ("drop",),
    "position": ("find_index",),
    "findIndex": ("find_index",),
    "find": ("index_of",),
    "indexOf": ("index_of",),
    "rfind": ("last_index_of",),
    "lastIndexOf": ("last_index_of",),
    "includes": ("contains",),
    "isEmpty": ("is_empty",),
    "distinct": ("unique",),
    "dedup": ("unique",),
    "dedupe": ("unique",),
    "uniq": ("unique",),
    "nub": ("unique",),
    "maximum": ("max",),
    "minimum": ("min",),
    "chunks": ("chunk",),
    "concat_map": ("flat_map",),
    "items": ("entries",),
    "has": ("contains_key", "contains"),
    "contains": ("contains_key",),
    "containsKey": ("contains_key",),
    "has_key": ("contains_key",),
    "hasKey": ("contains_key",),
    "delete": ("remove",),
    "erase": ("remove",),
    "set": ("insert",),
    "put": ("insert",),
    "flat_map": ("and_then",),
    "bind": ("and_then",),
    "value_or": ("unwrap_or",),
    "is_defined": ("is_some",),
    "ok_or": ("to_result",),
    "get_or": ("unwrap_or",),
    "get_or_default": ("get",),
    "getOrDefault": ("get",),
    "to_float": ("int_to_float", "parse_float"),
    "to_i": ("to_int", "float_to_int", "parse_int"),
    "to_integer": ("to_int", "float_to_int", "parse_int"),
    "float": ("int_to_float",),
    "to_int": ("float_to_int", "parse_int"),
    "int": ("float_to_int", "parse_int"),
    "println": ("print",),
    "print_line": ("print",),
    "puts": ("print",),
    "ceiling": ("ceil",),
    "index": ("index_of",),
    "substr": ("substring",),
    "charAt": ("char_at",),
    "replaceAll": ("replace",),
    "replace_all": ("replace",),
    "isnumeric": ("is_digit",),
    "is_numeric": ("is_digit",),
    "isdecimal": ("is_digit",),
    "sortBy": ("sort_by",),
    "sort_by_key": ("sort_by",),
    "groupBy": ("group_by",),
    "flat": ("flatten",),
    "flatMap": ("flat_map",),
    "every": ("all",),
    "some": ("any",),
    "foldl": ("fold",),
    "fold_left": ("fold",),
    "foldLeft": ("fold",),
    "unwrapOr": ("unwrap_or",),
    "isSome": ("is_some",),
    "isNone": ("is_none",),
    "toList": ("to_list", "entries", "to_chars"),
    "to_list": ("entries", "to_chars"),
}

# Spellings of an absent value in other languages; Geno's is `None`.
_NULL_NAMES = frozenset({"null", "nil", "none", "undefined", "NULL", "Nil"})

# Hints for a name with no one-for-one Geno replacement.
_FOREIGN_HINTS = {
    **FOREIGN_OPERATION_HINTS,
    "pow": "Geno writes powers with '**': a ** b",
    "math_pow": "Geno writes powers with '**': a ** b",
}


# A conversion function another language names after its result type.
# Other languages' type names: the Geno type (when the rewrite is certain)
# and the hint.
_FOREIGN_TYPE_HINTS: dict[str, tuple[str, str]] = {
    "Integer": ("Int", "Geno's integer type is Int"),
    "Long": ("Int", "Geno's integer type is Int, of any size"),
    "Short": ("Int", "Geno's integer type is Int"),
    "Boolean": ("Bool", "Geno's boolean type is Bool"),
    "Void": ("Unit", "A function that returns nothing returns Unit"),
    "Double": ("Float", "Geno's floating-point type is Float"),
    "Decimal": ("", "Geno's floating-point type is Float; Int is exact"),
    "Number": ("", "Write Int for whole numbers or Float for decimals"),
    "Char": ("String", "Geno has no character type: a character is a String"),
    "Str": ("String", "Geno's text type is String"),
    "Text": ("String", "Geno's text type is String"),
    "Dict": (
        "Map",
        "Geno's dictionary type is Map[K, V] (MutableMap[K, V] to change it in place)",
    ),
    "Dictionary": ("Map", "Geno's dictionary type is Map[K, V]"),
    "HashMap": (
        "Map",
        "Geno's dictionary type is Map[K, V] (MutableMap[K, V] to change it in place)",
    ),
    "HashSet": ("Set", "Geno's set type is Set[T]"),
    "Vector": ("Vec", "Geno's growable list is Vec[T]; List[T] is immutable"),
    "ArrayList": ("Vec", "Geno's growable list is Vec[T]; List[T] is immutable"),
    "Maybe": ("Option", "Geno's optional type is Option[T], with Some(value) and None"),
    "Either": (
        "",
        "Geno writes Result[T, E], the success type first, with Ok(value) and Err(error)",
    ),
    "None": ("Unit", "A function that returns nothing returns Unit"),
    "Any": ("", "Geno has no Any type: use a type parameter, as in func f[T](x: T)"),
    "Object": (
        "",
        "Geno has no Object type: use a type parameter, as in func f[T](x: T)",
    ),
}

_CONVERSION_NAMES = {
    "string": "string",
    "str": "string",
    "int": "int",
    "to_int": "int",
    "integer": "int",
    "float": "float",
    "to_float": "float",
    # A type's name converts (`Double(x)`); `double(x)` may as well multiply.
    "Double": "float",
}


def _conversion_target(name: str) -> str | None:
    """The Geno type that a call of ``int``, ``String`` or the like makes."""
    return _CONVERSION_NAMES.get(name) or _CONVERSION_NAMES.get(name.lower())


# Names in ``_FOREIGN_NAMES`` that name nothing but a function, also where
# they are not called: `xs.map(str)`. `size` or `lower` may be a variable.
_FUNCTION_ONLY_NAMES = frozenset(
    {"chr", "float", "int", "len", "ord", "println", "puts", "str"}
)


def _count_noun(count: int, noun: str) -> str:
    """``1 argument`` or ``2 arguments``."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _iteration_hint(iterable_type: Type) -> str:
    """How to loop over a value a ``for`` loop cannot iterate directly."""
    if isinstance(iterable_type, MapType):
        return (
            ". Loop over its entries, as in for (key, value) in m.entries() do, "
            "or over m.keys()"
        )
    if isinstance(iterable_type, MutableMapType):
        return ". Loop over its keys, as in for key in m.keys() do"
    if isinstance(iterable_type, VecType):
        return ". Loop over a copy of its elements: for x in v.to_list() do"
    if isinstance(iterable_type, SetType):
        return ". Loop over its elements as a list: for x in s.to_list() do"
    if isinstance(iterable_type, StringType):
        return ". Loop over its characters: for c in s.to_chars() do"
    if isinstance(iterable_type, IntType):
        return ". Loop over a range of numbers: for i in range(0, n) do"
    return ""


def _method_habit_hint(method_name: str, receiver_type: Type) -> str | None:
    """A hint for a method another language has and this receiver lacks."""
    if isinstance(receiver_type, ListType):
        if method_name == "join" and not isinstance(
            receiver_type.element_type, (StringType, AnyType, TypeVar)
        ):
            return (
                " join needs a List[String]: convert the elements first, as "
                'in xs.map(to_string).join(", ")'
            )
    habit = method_hint(type(receiver_type).__name__, method_name)
    return f" {habit}" if habit else None


def _index_read_hint(target_type: Type, compound_operator: str | None) -> str:
    """How to read from a container that ``x[i]`` cannot read."""
    if isinstance(target_type, MutableMapType):
        if compound_operator is not None:
            return (
                f": '{compound_operator}=' reads the entry it updates, and a "
                "MutableMap entry is read with get, which returns an Option; "
                f"write m[key] = m.get(key).unwrap_or(0) {compound_operator} value"
            )
        return ": read an entry with m.get(key), which returns an Option"
    if isinstance(target_type, VecType):
        if compound_operator is not None:
            return (
                f": '{compound_operator}=' reads the element it updates, and a "
                f"Vec element is read with get; write v[i] = v.get(i) "
                f"{compound_operator} value"
            )
        return ": read an element with v.get(i)"
    return ""


def _rename_fixes(
    name: str,
    candidates: Iterable[str],
    location: SourceLocation | None,
    *,
    operation: bool = True,
) -> tuple[str, tuple[Fix, ...]]:
    """The ' Did you mean ...?' hint for ``name`` and the fix that applies it.

    The hint names the nearest candidate. The fix is only attached when the
    correction is unambiguous: another language's name for the candidate,
    or a likely typo of a single candidate (see ``_likely_typo``). With
    ``operation``, ``name`` may be an operation that another language has and
    Geno does not, which is no typo of the nearest name.
    """
    if operation and name in _FOREIGN_HINTS:
        return f" {_FOREIGN_HINTS[name]}.", ()
    names = set(candidates) - {name}
    foreign = next(
        (target for target in _FOREIGN_NAMES.get(name, ()) if target in names), None
    )
    if foreign is not None:
        best: str | None = foreign
        confident = True
    elif operation and name in KNOWN_OPERATIONS:
        return "", ()
    else:
        best = _closest_name(name, names)
        confident = (
            best is not None
            and (
                _likely_typo(name, best, names)
                # `Strin`: a built-in type's name has no shorter neighbor.
                or (
                    best in _RESERVED_TYPE_NAMES and len(name) > 2 and best[:-1] == name
                )
            )
        )
    if best is None:
        return "", ()
    hint = f" Did you mean '{best}'?"
    if location is None or not confident:
        return hint, ()
    return hint, (replace_fix(location, name, best),)


def _shifted(location: SourceLocation, columns: int) -> SourceLocation:
    """``location`` moved right by ``columns`` on its line."""
    return SourceLocation(location.line, location.column + columns, location.filename)


def _literal_panic_message(call: FunctionCall) -> StringLiteral | None:
    """The string literal in `panic("m")` (or `panic(message: "m")`), if any."""
    if len(call.arguments) != 1:
        return None
    argument = call.arguments[0]
    if argument.name not in (None, "message"):
        return None
    return argument.value if isinstance(argument.value, StringLiteral) else None


def _geno_string(text: str) -> str:
    """``text`` written as a Geno string literal, for a diagnostic message."""
    import json

    return json.dumps(text, ensure_ascii=False)


# The escapes the lexer reads in a string literal (``_STRING_ESCAPE_MAP``).
_SOURCE_STRING_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def _geno_source_string(text: str) -> str:
    """``text`` as a one-line Geno string literal, for a fix to write."""
    return '"' + "".join(_SOURCE_STRING_ESCAPES.get(char, char) for char in text) + '"'


def _expected_value_end(
    example: ExampleClause, output: Identifier | FunctionCall
) -> SourceLocation | None:
    """Just after an example's expected value, parentheses around it included.

    The value's last token is the clause's last: the name written alone, or
    else the `)` that closes the call or the parentheses around the value.
    """
    last = example.end_location
    if last is None:
        return None
    if isinstance(output, Identifier) and last == output.location:
        return _shifted(last, len(output.name))
    return _shifted(last, 1)


def _example_inputs_text(example: ExampleClause, zero_input: bool) -> str:
    """An example's inputs as written in a diagnostic: ``1, 0``, ``()``."""
    from .doc_generator import _render_expr

    inputs = example.input_expr
    if zero_input:
        return "()"
    if isinstance(inputs, TupleExpr) and inputs.location == example.location:
        # Several inputs, which the parser wraps in an implicit tuple.
        return ", ".join(_render_expr(element) for element in inputs.elements)
    return str(_render_expr(inputs))


# The words of a name: `max_row2` and `maxRow2` are `max`, `row` and `2`.
# The keywords that can be a statement's only word or come before a value.
_STATEMENT_KEYWORDS = ("return", "break", "continue", "else", "end", "assert", "throw")

# Removed builtins whose replacement takes the same arguments.
_REMOVED_BUILTIN_RENAMES = {
    "contains_substring": "string_contains",
    "repeat_string": "string_repeat",
    "sort_strings": "sort",
}


def _is_stage_call(call: FunctionCall) -> bool:
    """Whether *call* is what a pipeline stage means.

    A stage may leave its arguments unnamed, however many there are.
    """
    return any(isinstance(arg.value, PlaceholderExpr) for arg in call.arguments)


def _name_arguments_fix(
    arguments: Sequence[CallArg], param_names: Sequence[str]
) -> tuple[Fix, ...]:
    """Insert ``name: `` before each argument of an all-positional call."""
    if (
        not arguments
        or len(arguments) > len(param_names)
        or not all(param_names)
        or any(arg.name is not None for arg in arguments)
    ):
        return ()
    insertions = [
        (arg._start, f"{name}: ")
        for arg, name in zip(arguments, param_names)
        if arg._start is not None
    ]
    if len(insertions) != len(arguments):
        return ()
    return (insert_fix("Name the arguments", insertions),)


def _named_argument_example(func_name: str | None, param_names: Sequence[str]) -> str:
    """Return ': f(a: ..., b: ...)' showing the call this rule wants.

    'use named arguments (e.g., param_name: value)' states the rule but not
    the labels, which are the part the caller is missing — spelling them out
    turns a lookup into a rewrite (#64).

    ``func_name`` is the callee as written, so a call through a module alias
    renders as ``S.substring(...)``. Without a name for it there is nothing to
    rewrite into, and the rule is stated the old way rather than illustrated
    with a call that would not parse.
    """
    if not func_name or not param_names or not all(param_names):
        return " (e.g., param_name: value)"
    rendered = ", ".join(f"{param}: ..." for param in param_names)
    return f": {func_name}({rendered})"


def _importable_function_names(source: str) -> list[str]:
    """Return the function names *source* exposes to a module that imports it."""
    return [defn.name for defn in _importable_functions(source)]


def _importable_functions(source: str) -> list[FunctionDef]:
    """Return the functions *source* exposes to a module that imports it.

    ``_resolve_import`` binds every top-level function when a module exports
    nothing and only the exported ones when it exports anything. A hint has to
    apply the same rule: naming a private function would send the caller to an
    import that leaves the error exactly where it was, only without a hint the
    second time round.
    """
    from .lexer import LexerError
    from .parser import parse
    from .parser_base import ParseError, ParseErrors

    try:
        program = parse(source)
    except (LexerError, ParseError, ParseErrors, RecursionError):
        # Hints are advisory: an invalid sibling must not replace the original
        # undefined-function diagnostic with a failure while building a hint.
        return []

    has_exports = TypeChecker._program_has_explicit_exports(program)
    return [
        defn
        for defn in program.definitions
        if isinstance(defn, FunctionDef) and (not has_exports or defn.exported)
    ]


def _may_call(
    function: FunctionDef, arguments: Sequence[CallArg], types: Sequence[Type]
) -> bool:
    """Whether a call with arguments of ``types`` can be meant for ``function``.

    Only what a name for something else would show is compared: the number of
    arguments and which built-in type each has. An Int may miss a conversion.
    """
    params = {param.name: param for param in function.params}
    required = sum(param.default_value is None for param in function.params)
    if not required <= len(arguments) <= len(params):
        return False
    for position, argument, type_ in zip(function.params, arguments, types):
        param = params.get(argument.name or "", position)
        wanted, given = param.param_type, str(type_).partition("[")[0]
        if isinstance(type_, (AnyType, TypeVar, TypeParam, NeverType)):
            continue
        if isinstance(wanted, FunctionType) or isinstance(type_, FuncType):
            if not (isinstance(wanted, FunctionType) and isinstance(type_, FuncType)):
                return False
        elif isinstance(wanted, SimpleType) and wanted.name not in function.type_params:
            builtin = (
                wanted.name in _BUILTIN_SIMPLE_TYPES
                or wanted.name in _PARAMETERIZED_BUILTIN_ARITY
                or wanted.name == "Tuple"
            )
            if {wanted.name, given} == {"Int", "Float"} or not builtin:
                continue
            if wanted.name != ("Tuple" if isinstance(type_, TupleType) else given):
                return False
    return True


@functools.cache
def _overloaded_builtins() -> Mapping[str, Collection[int]]:
    """The builtins that a method call names on receivers of several types.

    Each comes with how many parameters the functions of that name can have, its
    own apart.
    """
    signatures = {
        name: spec.signature
        for name, spec in source_builtin_specs().items()
        if spec.signature is not None
    }
    counts: dict[str, Collection[int]] = {"length": (1,), "sum": (1,)}
    counts.update(_OPTIONAL_ARGUMENT_COUNTS)
    for name in signatures:
        others = {
            len(signatures[other].param_types)
            for prefix in _METHOD_PREFIXES.values()
            if (other := f"{prefix}_{name}") in signatures
        }
        if others:
            counts.setdefault(name, others)
    return counts


@functools.cache
def _stdlib_module_names() -> frozenset[str]:
    """The names of the shipped standard modules (``Math``, ``List``, ...)."""
    try:
        return frozenset(
            path.stem for path in (Path(__file__).parent / "std").glob("*.geno")
        )
    except OSError:  # pragma: no cover - unreadable install tree
        return frozenset()


def _suggested_parameter(name: str, param_names: list[str]) -> str | None:
    """The parameter a misspelled argument name (``fill``) most likely means."""
    return _closest_name(name, set(param_names)) or next(
        (
            param
            for param in param_names
            if param.startswith(name) or name.startswith(param)
        ),
        None,
    )


def _unknown_parameter(name: str, param_names: list[str]) -> str:
    """``Unknown parameter name: fill. Did you mean 'fill_char'? ...``."""
    message = f"Unknown parameter name: {name}."
    best = _suggested_parameter(name, param_names)
    if best is not None:
        message += f" Did you mean '{best}'?"
    if param_names:
        message += f" The parameters are {', '.join(param_names)}"
    return message


def _condition_hint(condition: Type) -> str:
    """How to test a value that is not a Bool (``if xs``, ``if count``)."""
    if isinstance(condition, OptionType):
        return (
            ". Test it with value.is_some(), or bind its value with "
            "'if let Some(v) = value then'"
        )
    if isinstance(condition, (IntType, FloatType)):
        return ". Compare it, as in value != 0"
    if isinstance(condition, (ListType, StringType, MapType, SetType)):
        return ". Test it with value.is_empty() or not value.is_empty()"
    return ""


def _capitalized_module(name: str) -> str | None:
    """``Math`` for ``math``: a standard module written in lower case."""
    if not name.islower():
        return None
    for module in _stdlib_module_names():
        if module.lower() == name:
            return module
    return None


def _stdlib_function_modules() -> dict[str, dict[str, FunctionDef]]:
    """Map each standard-library function name to its definition by module.

    Derived from the shipped ``std/*.geno`` sources rather than a hand-kept
    table, so the hints cannot drift as the standard library changes.
    """
    global _STDLIB_FUNCTION_MODULES
    if _STDLIB_FUNCTION_MODULES is not None:
        return _STDLIB_FUNCTION_MODULES

    index: dict[str, dict[str, FunctionDef]] = {}
    try:
        sources = sorted((Path(__file__).parent / "std").glob("*.geno"))
    except OSError:  # pragma: no cover - unreadable install tree
        sources = []
    for path in sources:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:  # pragma: no cover - unreadable module
            continue
        for defn in _importable_functions(text):
            index.setdefault(defn.name, {}).setdefault(path.stem, defn)

    _STDLIB_FUNCTION_MODULES = index
    return index


def _project_function_modules(
    filename: str,
    cache: dict[str, dict[str, dict[str, FunctionDef]]],
) -> dict[str, dict[str, FunctionDef]]:
    """Map function names to their definitions by sibling project module.

    A manifest's ``files`` list declares which modules make up the project but
    does not bring their declarations into scope, so calling a sibling's
    function without ``import Lib`` fails with a bare 'Undefined function'
    and no mention of the module that has it (#74).

    Derived from the declared sources the same way the standard-library index
    is, and keyed by the calling file so a module is never offered as an
    import of itself.

    ``cache`` belongs to one TypeChecker rather than the module: the standard
    library cannot change under a running process but a project's own sources
    can, and a long-lived one (the LSP, ``geno watch``) would otherwise keep
    hinting from the sources as they were at the first undefined name.
    """
    cached = cache.get(filename)
    if cached is not None:
        return cached

    index: dict[str, dict[str, FunctionDef]] = {}
    try:
        from .project_graph import ProjectGraph, ProjectGraphError

        source = Path(filename)
        try:
            graph = ProjectGraph.discover(source)
        except ProjectGraphError:  # pragma: no cover - unusable manifest
            graph = None
        if graph is not None and graph.root is not None:
            current = source.resolve()
            for resolved in graph.files:
                if resolved.is_dependency or resolved.path.resolve() == current:
                    continue
                try:
                    text = resolved.path.read_text(encoding="utf-8-sig")
                except OSError:  # pragma: no cover - unreadable sibling
                    continue
                for defn in _importable_functions(text):
                    index.setdefault(defn.name, {}).setdefault(
                        resolved.module_name, defn
                    )
    except (OSError, ValueError):  # pragma: no cover - unresolvable path
        index = {}

    cache[filename] = index
    return index


def _import_hint(
    name: str,
    imported: Mapping[str, str | None],
    defining_modules: Iterable[str],
) -> str:
    """Phrase the import hint for the modules that define ``name``.

    ``imported`` maps each already-imported module to its alias, or to None
    when imported plainly. A plain import puts the name in scope unqualified,
    so it cannot be what is missing and is left out of the hint. An aliased
    import exposes only the qualified form, so the fix there is to qualify the
    call rather than to import the module again.
    """
    qualified: list[str] = []
    to_import: list[str] = []
    for module in defining_modules:
        if module not in imported:
            to_import.append(module)
            continue
        alias = imported[module]
        if alias is not None:
            qualified.append(f"{alias}.{name}")

    if qualified:
        listed = " or ".join(f"'{form}'" for form in qualified)
        return f" Did you mean {listed}?"
    if not to_import:
        return ""
    if len(to_import) == 1:
        return f" Did you forget to 'import {to_import[0]}'?"
    listed = ", ".join(f"'import {module}'" for module in to_import)
    return f" It is defined in {listed}; import the one you mean."


# Builtins Geno 0.6 removed as duplicates or one-liners (proposal 0010), with
# what to write instead.
_REMOVED_BUILTINS: dict[str, str] = {
    "contains_substring": "text.contains(substring)",
    "is_numeric_string": "parse_int(text).is_some()",
    "is_permutation": "a.sort() == b.sort()",
    "is_positive": "n > 0",
    "is_sorted": "xs == xs.sort()",
    "repeat_string": "text.repeat(count)",
    "sort_strings": "items.sort()",
    "square": "x * x",
}


def _removed_builtin_hint(name: str) -> str:
    replacement = _REMOVED_BUILTINS.get(name)
    if replacement is None:
        return ""
    return f" '{name}' was removed in Geno 0.6; write {replacement}."


def _suggest_import(name: str, imported: Mapping[str, str | None]) -> str:
    """Return an import hint when a standard module defines ``name``.

    Forgetting the import for a helper that feels built in (``char_at``,
    ``sqrt``, ``chunk``) is a common first failure, and 'Undefined function'
    alone does not point at the fix.
    """
    return _import_hint(name, imported, _stdlib_function_modules().get(name, {}))


def _project_functions(
    name: str,
    location: SourceLocation | None,
    cache: dict[str, dict[str, dict[str, FunctionDef]]],
) -> Mapping[str, FunctionDef]:
    """The definitions of ``name`` in the other modules of the project."""
    if location is None:
        return {}
    filename = location.filename
    if not filename or filename.startswith("<"):
        return {}
    return _project_function_modules(filename, cache).get(name, {})


# =============================================================================
# Type Checker
# =============================================================================


# Type-directed builtins (proposal 0021): each call carries the codec of its type.
TYPED_JSON_BUILTINS = frozenset({"json_decode", "json_encode", "json_encode_pretty"})


def check_each_module(
    names: Iterable[str],
    imports: Mapping[str, Collection[str]],
    check: Callable[[str], None],
    *,
    from_file: bool = False,
) -> None:
    """Call ``check`` on each module and raise all the type errors together.

    ``names`` has dependencies first. A module that imports a broken one is
    skipped: what it lacks from there would be reported as its own mistakes.
    ``from_file`` is as in ``explain_unknown_module``.
    """
    broken: set[str] = set()
    errors: list[TypeError] = []
    for name in names:
        if not broken.isdisjoint(imports.get(name, ())):
            broken.add(name)
            continue
        try:
            check(name)
        except TypeError as error:
            broken.add(name)
            for one in error.errors if isinstance(error, TypeErrors) else [error]:
                message = explain_unknown_module(
                    one.message, one.location.filename, from_file=from_file
                )
                if message != one.message:
                    code = ErrorCode.PROJECT_RESOLUTION_ERROR if from_file else None
                    one = TypeError(message, one.location, code)
                errors.append(one)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise TypeErrors(errors)


class TypeChecker(ExhaustivenessMixin):
    """
    Type checker for Geno programs.

    Performs static type checking to verify that:
    - All expressions have valid types
    - Type annotations match actual types
    - Variables are defined before use
    - Assignments respect mutability

    Example:
        checker = TypeChecker()
        checker.check_program(program)  # Raises TypeError on failure
    """

    def __init__(
        self,
        target_profile: TargetProfile | None = None,
        *,
        example_policy: str | None = None,
    ) -> None:
        if example_policy is not None and example_policy not in VALID_EXAMPLE_POLICIES:
            allowed = ", ".join(f'"{item}"' for item in VALID_EXAMPLE_POLICIES)
            raise ValueError(
                f"Invalid example_policy '{example_policy}'; expected one of {allowed}"
            )
        self._example_policy: str = example_policy or "all"
        self._example_policy_explicit: bool = example_policy is not None
        self.global_env = TypeEnv()
        self.type_defs: dict[str, TypeDefInfo] = {}
        self.type_aliases: dict[str, tuple[list[str], TypeAnnotation | Type]] = {}
        self._scoped_type_defs: dict[str, TypeDefInfo] = {}
        self.func_param_names: dict[
            str, list[str]
        ] = {}  # Store param names for named arg support
        self.func_default_counts: dict[
            str, int
        ] = {}  # Number of default params per function
        self.current_return_type: Type | None = None
        self._in_async_function: bool = False
        self._in_main_function: bool = False
        # Each `await` of the program, by where its operand starts.
        self._awaits: dict[tuple[int, int], SourceLocation] = {}
        # Whether the code checked is in a part of a comprehension that runs
        # once for each element, where `await` cannot stand.
        self._in_comprehension = False
        self._lambda_return_types: list[tuple[Expression, Type]] | None = None
        self._lambda_propagations: list[tuple[PropagateExpr, Type]] | None = None
        self._lambda_capture_env: TypeEnv | None = None
        # Proposal 0019. The names the unit whose effects are being inferred
        # owns, and per unit node (function or lambda) the owned names its
        # last real check computed. Per write statement, the classification
        # its last real check recorded. Both tables keep the node itself next
        # to the value, so an id is never reused while it is a key.
        self._owned_names: frozenset[str] = frozenset()
        self._unit_owned_names: dict[
            int, tuple[FunctionDef | LambdaExpr, frozenset[str]]
        ] = {}
        self._write_classifications: dict[
            int, tuple[Statement | FunctionCall | PipelineStage, _WriteClassification]
        ] = {}
        # Above zero while effect inference re-checks expressions in its own
        # approximate environment; those re-checks record no ownership or
        # write facts, so the real check's stay authoritative.
        self._effect_inference_depth: int = 0
        # During the first stabilization pass, record the names whose types
        # inference reads. None disables tracking (including on complex reads).
        self._effect_reads: set[str] | None = None
        # While an E310 is explained, the sites that charged each effect;
        # None the rest of the time.
        self._effect_origins: dict[str, list[_EffectSite]] | None = None
        # While an E310 is explained, the lambdas the function binds with
        # `let`, by name, so a call of one names the write inside it.
        self._local_lambdas: dict[str, LambdaExpr] = {}
        self._lambdas_being_explained: set[int] = set()
        # While an E310 is explained: the scope each closure in
        # ``_local_lambdas`` is defined in, by ``id`` of its lambda.
        self._local_lambda_scopes: dict[int, TypeEnv] = {}
        self.errors: list[TypeError] = []
        # Errors of patterns matched against a type that nothing has decided,
        # with its variable, and the variables reported where they come from.
        self._open_pattern_errors: list[tuple[TypeError, str]] = []
        self._reported_open_types: set[str] = set()
        # Opt-in for tools (the language server): every local the checker
        # binds, as (location of its binding construct, name, type). When set,
        # check_project_graph also keeps each module's checker here.
        self.binding_types: list[tuple[SourceLocation, str, Type]] | None = None
        # With ``binding_types``: each local's use and the binding it resolves to.
        self.binding_uses: list[tuple[SourceLocation, SourceLocation]] = []
        # With ``binding_types``: each field or method name written after a
        # `.` or in an update, and what it resolves to, as (location, the
        # field's type as ``Module.Type``, field) or (location, "", function),
        # with "" for a builtin, also where a call names one that is hidden.
        self.member_uses: list[tuple[SourceLocation, str, str]] = []
        # Set once every function's inferred effects have settled. They do
        # not when an error stops checking before stabilization, so a tool
        # (the language server's hover) must not report effects inferred
        # then.
        self.effects_settled: bool = False
        # The type of the expression statement checked last: a function body
        # that ends with one may be missing its `return`.
        # The type of each expression statement of the function being checked.
        self._statement_types: dict[int, Type] = {}
        self.module_checkers: dict[str, TypeChecker] = {}
        self._user_defined_names: set[str] = set()
        # Module-level constants: name -> type, rebuilt per check_program.
        self._module_constants: dict[str, Type] = {}
        self._constructors: dict[str, _ConstructorBinding] = {}
        self._import_summaries: dict[str, _ModuleImportSummary] = {}
        # The same for every module imported so far: the REPL checks each
        # input with one checker, and later inputs use earlier imports.
        self._module_summaries: dict[str, _ModuleImportSummary] = {}
        self._loop_depth: int = 0
        self._is_app_mode: bool = False
        self._resolving_aliases: set[str] = set()
        self._resolved_type_cache: dict[
            tuple[int, tuple[str, ...], tuple[str, ...]], Type
        ] = {}
        # Type parameters of the generic function whose body is being checked,
        # with their bounds closed under implication. Inside that body each
        # one resolves to a rigid TypeParam.
        self._rigid_type_params: dict[str, frozenset[str]] = {}
        self._declared_user_types: list[dict[str, TypeDef]] = []
        self._trait_self_type_depth = 0
        self._target_profile = target_profile
        self._target_rejected: dict[str, str] = {}
        self._imported_module_names: dict[str, str | None] = {}
        self._imports: list[ImportStatement] = []
        # Unqualified names that two directly imported modules both export.
        self._ambiguous_imported_names: dict[str, tuple[str, ...]] = {}
        # Unqualified names that one imported module re-exports with different
        # definitions -> what to report where they are used.
        self._ambiguous_reexports: dict[str, str] = {}
        self._project_module_index: dict[str, dict[str, dict[str, FunctionDef]]] = {}
        self._fresh_tv_counter: int = 0

        # Module namespace for qualified imports: alias/name → {symbol: Type}
        self._module_exports: dict[str, dict[str, Type]] = {}
        # Module param names for qualified calls: alias/name → {func: [param_names]}
        self._module_param_names: dict[str, dict[str, list[str]]] = {}
        self._module_default_counts: dict[str, dict[str, int]] = {}
        # Names unusable as Module.name -> what to report where they are used.
        self._module_ambiguous_names: dict[str, dict[str, str]] = {}
        # Generic functions visible unqualified, and reachable as Module.name.
        self._generic_functions: dict[str, GenericSignature] = {}
        self._module_generic_functions: dict[str, dict[str, GenericSignature]] = {}
        # Generic functions referenced as values, checked once the program is,
        # so each has its type arguments determined by its context.
        self._generic_value_refs: list[Expression] = []
        # Calls of `json_decode`, `json_encode` and `json_encode_pretty`:
        # each one's codec is built once its type is settled (proposal 0021).
        self._typed_json_calls: list[FunctionCall] = []
        self._typed_json_names: list[Identifier] = []
        # The ids of the names above that are the callee of such a call.
        self._typed_json_callees: set[int] = set()
        # The `x.name` whose `x` is being checked, for hints about what `x` is.
        self._access_checked: FieldAccess | None = None
        # The pipeline stage being checked: `xs.name` there is already called.
        self._stage_checked: Expression | None = None
        self._stage_receiver: Type = _ANY_TYPE  # its first argument, if piped
        # The first argument of the call being checked and the scope of both,
        # once it has been checked (``_check_receiver``).
        self._known_receiver: tuple[Expression, TypeEnv] | None = None
        # The last expression that its place gave another type than it has
        # alone, and the type it has alone.
        self._remade: tuple[Expression, Type] | None = None
        # The call whose result the statement being checked does not use.
        self._discarded_call: Expression | None = None

        # The function or test block being checked, and each variable it assigns
        # without declaring it: the error that says so and the value's type.
        self._unit_body: list[Statement] = []
        self._assigned_names: tuple[list[Statement], set[str]] = ([], set())
        self._undeclared: dict[str, tuple[TypeError, Type]] = {}
        # Names that a failed import or a rejected impl would have bound.
        self._lost_names: set[str] = set()
        # The ids of impl blocks whose methods have no types to check.
        self._rejected_impls: set[int] = set()
        # The traits and types an impl with an unknown name was written for.
        self._lost_impls: set[str] = set()

        # Trait support
        self.trait_defs: dict[str, TraitDef] = {}
        # (trait_name, type_name) -> {method_name: FuncType}
        self.impl_registry: dict[tuple[str, str], dict[str, FuncType]] = {}
        # method_name -> [(trait_name, TraitDef)]
        self.trait_methods: dict[str, list[tuple[str, TraitDef]]] = {}

        # Initialize built-in types
        self._init_builtins()
        # The builtins alone: a program's own function or trait method takes
        # the name of one in the global environment, not here.
        self._builtin_env = TypeEnv(bindings=dict(self.global_env.bindings))

    def _init_builtins(self) -> None:
        """Initialize built-in types and functions."""
        global _DEFAULT_BUILTIN_CHECKER_STATE

        cached = _DEFAULT_BUILTIN_CHECKER_STATE
        if cached is not None:
            self.type_defs = {
                name: _clone_type_def_info(info)
                for name, info in cached.type_defs.items()
            }
            self._bind_builtin_constructors()
            self.builtin_types = {
                name: (func_type, list(param_names))
                for name, (func_type, param_names) in cached.builtin_types.items()
            }
            self._target_rejected = {}

            if self._target_profile is None:
                self.global_env.bindings.update(cached.global_env_bindings)
                self.func_param_names.update(
                    {
                        name: list(param_names)
                        for name, param_names in cached.func_param_names.items()
                    }
                )
                return

            for name, type_ in cached.global_env_bindings.items():
                if not self._target_profile.is_available(name):
                    self._target_rejected[name] = (
                        self._target_profile.rejection_message(name)
                    )
                    continue
                self.global_env.bindings[name] = type_
                self.func_param_names[name] = list(cached.func_param_names[name])
            return

        # Built-in type constructors
        self.type_defs["Option"] = TypeDefInfo(
            name="Option",
            type_params=["T"],
            variants={
                "Some": [("value", TypeVar("T"))],
                "None": [],
            },
        )
        self.type_defs["Result"] = TypeDefInfo(
            name="Result",
            type_params=["T", "E"],
            variants={
                "Ok": [("value", TypeVar("T"))],
                "Err": [("error", TypeVar("E"))],
            },
        )
        self.type_defs["JsonValue"] = TypeDefInfo(
            name="JsonValue",
            type_params=[],
            variants={
                "JsonString": [("value", StringType())],
                "JsonInt": [("value", IntType())],
                "JsonFloat": [("value", FloatType())],
                "JsonBool": [("value", BoolType())],
                "JsonNull": [],
                "JsonArray": [("items", ListType(UserType("JsonValue")))],
                "JsonObject": [
                    (
                        "entries",
                        ListType(TupleType((StringType(), UserType("JsonValue")))),
                    )
                ],
            },
        )

        self.type_defs["HttpResponse"] = TypeDefInfo(
            name="HttpResponse",
            type_params=[],
            variants={
                "HttpResponse": [
                    ("status", IntType()),
                    ("body", StringType()),
                    ("headers", ListType(TupleType((StringType(), StringType())))),
                ],
            },
        )

        self.type_defs["HttpRequest"] = TypeDefInfo(
            name="HttpRequest",
            type_params=[],
            variants={
                "HttpRequest": [
                    ("method", StringType()),
                    ("path", StringType()),
                    ("query", StringType()),
                    ("headers", ListType(TupleType((StringType(), StringType())))),
                    ("body", StringType()),
                ],
            },
        )

        self.type_defs["ProcessResult"] = TypeDefInfo(
            name="ProcessResult",
            type_params=[],
            variants={
                "ProcessResult": [
                    ("exit_code", IntType()),
                    ("stdout", StringType()),
                    ("stderr", StringType()),
                ],
            },
        )

        self.type_defs["FileKind"] = TypeDefInfo(
            name="FileKind",
            type_params=[],
            variants={
                "FileKindFile": [],
                "FileKindDirectory": [],
                "FileKindSymlink": [],
                "FileKindOther": [],
            },
        )

        self.type_defs["FileMetadata"] = TypeDefInfo(
            name="FileMetadata",
            type_params=[],
            variants={
                "FileMetadata": [
                    ("kind", UserType("FileKind")),
                    ("size", IntType()),
                    ("modified_ms", IntType()),
                ],
            },
        )

        self._bind_builtin_constructors()

        # Built-in functions: source name -> FuncType
        resolved_builtin_types = {
            name: (spec.signature, list(spec.source_param_names))
            for name, spec in source_builtin_specs().items()
            if spec.signature is not None
        }

        self.builtin_types = resolved_builtin_types
        # Builtins rejected by target profile (name -> rejection message)
        self._target_rejected = {}

        for name, (type_, param_names) in resolved_builtin_types.items():
            if (
                self._target_profile is not None
                and not self._target_profile.is_available(name)
            ):
                self._target_rejected[name] = self._target_profile.rejection_message(
                    name
                )
                continue
            self.global_env.bind(name, type_)
            self.func_param_names[name] = param_names

        if self._target_profile is None and _DEFAULT_BUILTIN_CHECKER_STATE is None:
            _DEFAULT_BUILTIN_CHECKER_STATE = _BuiltinCheckerState(
                type_defs={
                    name: _clone_type_def_info(info)
                    for name, info in self.type_defs.items()
                },
                builtin_types={
                    name: (func_type, tuple(param_names))
                    for name, (func_type, param_names) in resolved_builtin_types.items()
                },
                global_env_bindings=dict(self.global_env.bindings),
                func_param_names={
                    name: tuple(param_names)
                    for name, param_names in self.func_param_names.items()
                },
            )

    def _bind_builtin_constructors(self) -> None:
        """Bind the constructors of the built-in types."""
        for type_info in self.type_defs.values():
            for constructor_name in type_info.variants:
                self._constructors[constructor_name] = _ConstructorBinding(
                    type_info, constructor_name
                )

    def _error(
        self,
        message: str,
        location: SourceLocation,
        error_code: ErrorCode | None = ErrorCode.TYPE_MISMATCH,
        fixes: Sequence[Fix] = (),
    ) -> TypeError:
        """Create and record a type error."""
        error = TypeError(message, location, error_code, fixes)
        self.errors.append(error)
        return error

    def _open_type_error(
        self,
        type_: Type | None,
        message: str,
        location: SourceLocation,
        error_code: ErrorCode | None = ErrorCode.TYPE_MISMATCH,
    ) -> None:
        """Report, where a value of *type_* comes from, that nothing decides it."""
        variables: dict[str, TypeVar] = {}
        if type_ is not None:
            self._freshen_type_vars(type_, "", variables)
        self._reported_open_types.update(variables)
        self._error(message, location, error_code)

    def _already_reported(self, type_: Type) -> bool:
        """Whether an expression has no type because of an error in it, such as
        an undefined name: what uses it then reports nothing further."""
        return isinstance(type_, AnyType) and bool(self.errors)

    def _left_open(self, type_: Type, errors_before: int) -> bool:
        """Whether nothing has decided ``type_`` and no error says why.

        ``errors_before`` counts the errors before its expression was checked.
        """
        if len(self.errors) > errors_before:
            return False
        if self._contains_any(type_):
            return not self.errors
        return self._has_type_vars(type_)

    def _usable_as(self, type_: Type, wanted: type[Type]) -> bool:
        """Whether a value may stand where a ``wanted`` is required: it is one,
        its expression never returns, or an error in it is already reported."""
        return isinstance(type_, (wanted, NeverType)) or self._already_reported(type_)

    @contextmanager
    def _with_declared_type_defs(
        self, type_defs: Iterable[TypeDef], module_name: str | None
    ) -> Iterator[None]:
        """Temporarily expose in-scope user type names before full collection."""
        declared = {defn.name: defn for defn in type_defs}
        for name, defn in declared.items():
            defn._json_constructor_scope = f"{module_name or ''}.{name}"
            # An alias resolves before a type: the module's own type hides an
            # alias it imports under the same name.
            self.type_aliases.pop(name, None)
        if not declared:
            yield
            return

        self._declared_user_types.append(declared)
        self._resolved_type_cache.clear()
        try:
            yield
        finally:
            self._declared_user_types.pop()
            self._resolved_type_cache.clear()

    def _user_type_info(self, type_: UserType) -> TypeDefInfo | None:
        if type_.definition_scope:
            return self._scoped_type_defs.get(type_.definition_scope)
        return self.type_defs.get(type_.name)

    def _declared_user_type(self, name: str) -> tuple[list[str], str] | None:
        """Return declared type parameters for a known user-defined type."""
        for declared in reversed(self._declared_user_types):
            if name in declared:
                return declared[name].type_params, declared[
                    name
                ]._json_constructor_scope
        type_info = self.type_defs.get(name)
        if type_info is not None:
            return type_info.type_params, type_info.json_constructor_scope
        return None

    @staticmethod
    def _raise_type_arity_error(
        name: str, expected: int, actual: int, location: SourceLocation
    ) -> None:
        """Raise a consistent wrong-arity error for a type annotation."""
        if actual == 0:
            raise TypeError(
                f"Type '{name}' expects {expected} type parameter(s) "
                f"but none were provided",
                location,
                ErrorCode.TYPE_WRONG_ARITY,
            )
        raise TypeError(
            f"Type '{name}' expects {expected} type parameter(s) but got {actual}",
            location,
            ErrorCode.TYPE_WRONG_ARITY,
        )

    def _validate_type_aliases(self, aliases: Iterable[TypeAlias]) -> None:
        """Resolve alias targets eagerly so invalid aliases fail even if unused."""
        for alias in aliases:
            self._resolve_type(alias.target_type, alias.type_params)

    @staticmethod
    def _type_annotation_names(type_annot: TypeAnnotation) -> set[str]:
        """Return simple type names referenced by a type annotation."""
        if isinstance(type_annot, SimpleType):
            simple_names = {type_annot.name}
            for param in type_annot.type_params:
                simple_names.update(TypeChecker._type_annotation_names(param))
            return simple_names
        if isinstance(type_annot, FunctionType):
            function_names: set[str] = set()
            for param in type_annot.param_types:
                function_names.update(TypeChecker._type_annotation_names(param))
            function_names.update(
                TypeChecker._type_annotation_names(type_annot.return_type)
            )
            return function_names
        return set()

    def _hidden_exported_type_names(
        self,
        annotations: Iterable[TypeAnnotation],
        *,
        visible_names: set[str],
        type_params: Iterable[str] = (),
        local_aliases: dict[str, TypeAlias] | None = None,
    ) -> list[str]:
        """Return non-visible type names referenced by exported annotations."""
        local_type_params = set(type_params)
        alias_map = local_aliases or {}
        hidden_names: set[str] = set()
        for annotation in annotations:
            hidden_names.update(
                self._hidden_exported_type_annotation_names(
                    annotation,
                    visible_names=visible_names,
                    type_params=local_type_params,
                    local_aliases=alias_map,
                )
            )
        return sorted(hidden_names)

    def _hidden_exported_type_annotation_names(
        self,
        type_annot: TypeAnnotation,
        *,
        visible_names: set[str],
        type_params: set[str],
        local_aliases: dict[str, TypeAlias],
        seen_aliases: frozenset[str] | None = None,
    ) -> set[str]:
        """Return hidden type names, expanding transparent local aliases."""
        seen_aliases = seen_aliases or frozenset()
        if isinstance(type_annot, SimpleType):
            hidden_names: set[str] = set()
            name = type_annot.name
            if name not in visible_names and name not in type_params:
                alias = local_aliases.get(name)
                if alias is not None and name not in seen_aliases:
                    hidden_names.update(
                        self._hidden_exported_type_annotation_names(
                            alias.target_type,
                            visible_names=visible_names,
                            type_params=set(alias.type_params),
                            local_aliases=local_aliases,
                            seen_aliases=seen_aliases | {name},
                        )
                    )
                else:
                    hidden_names.add(name)
            for param in type_annot.type_params:
                hidden_names.update(
                    self._hidden_exported_type_annotation_names(
                        param,
                        visible_names=visible_names,
                        type_params=type_params,
                        local_aliases=local_aliases,
                        seen_aliases=seen_aliases,
                    )
                )
            return hidden_names
        if isinstance(type_annot, FunctionType):
            hidden_names = set()
            for param in type_annot.param_types:
                hidden_names.update(
                    self._hidden_exported_type_annotation_names(
                        param,
                        visible_names=visible_names,
                        type_params=type_params,
                        local_aliases=local_aliases,
                        seen_aliases=seen_aliases,
                    )
                )
            hidden_names.update(
                self._hidden_exported_type_annotation_names(
                    type_annot.return_type,
                    visible_names=visible_names,
                    type_params=type_params,
                    local_aliases=local_aliases,
                    seen_aliases=seen_aliases,
                )
            )
            return hidden_names
        return set()

    def _report_hidden_exported_types(
        self,
        *,
        kind: str,
        name: str,
        hidden_names: list[str],
        location: SourceLocation,
    ) -> None:
        """Report an exported definition that exposes private types."""
        hidden = ", ".join(hidden_names)
        plural = "s" if len(hidden_names) != 1 else ""
        self._error(
            f"Exported {kind} '{name}' references non-exported type{plural}: {hidden}",
            location,
        )

    def _validate_exported_type_surface(
        self,
        aliases: Iterable[TypeAlias],
        type_defs: Iterable[TypeDef],
        functions: Iterable[FunctionDef],
        *,
        has_exports: bool,
    ) -> None:
        """Reject exported APIs that expose non-exported module-local types."""
        if not has_exports:
            return

        alias_list = list(aliases)
        type_def_list = list(type_defs)
        function_list = list(functions)
        local_aliases = {alias.name: alias for alias in alias_list}
        current_type_names = {defn.name for defn in type_def_list} | {
            alias.name for alias in alias_list
        }
        exported_current_names = {
            defn.name
            for defn in type_def_list
            if bool(getattr(defn, "exported", False))
        } | {
            alias.name
            for alias in alias_list
            if bool(getattr(alias, "exported", False))
        }
        externally_visible_names = (
            set(self.type_defs) | set(self.type_aliases)
        ) - current_type_names
        visible_names = (
            set(_RESERVED_TYPE_NAMES)
            | externally_visible_names
            | exported_current_names
        )

        for alias in alias_list:
            if not bool(getattr(alias, "exported", False)):
                continue
            hidden_names = self._hidden_exported_type_names(
                [alias.target_type],
                visible_names=visible_names,
                type_params=alias.type_params,
                local_aliases=local_aliases,
            )
            if hidden_names:
                self._report_hidden_exported_types(
                    kind="type alias",
                    name=alias.name,
                    hidden_names=hidden_names,
                    location=alias.location,
                )

        for type_def in type_def_list:
            if not bool(getattr(type_def, "exported", False)):
                continue
            field_annotations = [
                field_type
                for variant in type_def.variants
                for _field_name, field_type in variant.fields
            ]
            hidden_names = self._hidden_exported_type_names(
                field_annotations,
                visible_names=visible_names,
                type_params=type_def.type_params,
                local_aliases=local_aliases,
            )
            if hidden_names:
                self._report_hidden_exported_types(
                    kind="type",
                    name=type_def.name,
                    hidden_names=hidden_names,
                    location=type_def.location,
                )

        for function_def in function_list:
            if not bool(getattr(function_def, "exported", False)):
                continue
            annotations = [param.param_type for param in function_def.params] + [
                function_def.return_type
            ]
            hidden_names = self._hidden_exported_type_names(
                annotations,
                visible_names=visible_names,
                type_params=function_def.type_params,
                local_aliases=local_aliases,
            )
            if hidden_names:
                self._report_hidden_exported_types(
                    kind="function",
                    name=function_def.name,
                    hidden_names=hidden_names,
                    location=function_def.location,
                )

    def _is_hashable_type(
        self,
        type_: Type,
        hashable_params: Mapping[str, bool] | None = None,
        seen: frozenset[tuple[str, tuple[bool, ...]]] = frozenset(),
    ) -> bool:
        """Return whether values of *type_* can be used as stable hash keys.

        ``hashable_params`` says it of the type parameters in scope, while the
        fields of a type definition are read.
        """
        if isinstance(type_, TypeVar):
            return hashable_params is None or hashable_params.get(type_.name, True)
        if isinstance(type_, (AnyType, NeverType)):
            return True
        if isinstance(type_, TypeParam):
            # Without a bound a caller may instantiate it with a list.
            return type_.has_bound("Hash")
        if isinstance(
            type_, (IntType, FloatType, BoolType, StringType, BytesType, UnitType)
        ):
            return True

        def hashable(part: Type) -> bool:
            return self._is_hashable_type(part, hashable_params, seen)

        if isinstance(type_, TupleType):
            return all(map(hashable, type_.element_types))
        if isinstance(type_, OptionType):
            return hashable(type_.value_type)
        if isinstance(type_, ResultType):
            return hashable(type_.ok_type) and hashable(type_.err_type)
        if isinstance(type_, UserType):
            type_info = self._user_type_info(type_)
            if type_info is None:
                return True
            # All that matters of an argument is whether it is hashable. Knowing
            # a visited type by that also ends the search where it recurs at
            # ever larger arguments, as in an ``N[A]`` holding an ``N[List[A]]``.
            args = tuple(map(hashable, type_.type_args))
            key = (type_.definition_scope or type_.name, args)
            if key in seen:
                return True
            params = dict(zip(type_info.type_params, args))
            next_seen = seen | {key}
            return all(
                self._is_hashable_type(field_type, params, next_seen)
                for fields in type_info.variants.values()
                for _field_name, field_type in fields
            )
        return False

    def _validate_hashable_key_type(
        self, collection_name: str, role: str, key_type: Type, location: SourceLocation
    ) -> None:
        if not self._is_hashable_type(key_type):
            rigid = sorted(
                {t.name for t in self._iter_types(key_type) if isinstance(t, TypeParam)}
            )
            if rigid:
                names = ", ".join(f"'{name}'" for name in rigid)
                bounds = ", ".join(f"{name}: Hash" for name in rigid)
                self._error(
                    f"{collection_name} {role} type must be hashable, got "
                    f"{key_type}; type parameter {names} may be a list, which "
                    f"cannot be hashed. Declare the bound: [{bounds}]",
                    location,
                )
                return
            self._error(
                f"{collection_name} {role} type must be hashable, got {key_type}",
                location,
            )

    @staticmethod
    def _iter_types(type_: Type) -> Iterator[Type]:
        """Yield *type_* and every type nested inside it."""
        yield type_
        parts = type_children(type_)
        if parts is not None:
            for child in parts[0]:
                yield from TypeChecker._iter_types(child)

    def _validate_keyed_collection_type(
        self, type_: Type, location: SourceLocation
    ) -> None:
        """Validate hash-key contracts inside maps and sets."""
        if isinstance(type_, MapType):
            self._validate_hashable_key_type("Map", "key", type_.key_type, location)
        elif isinstance(type_, MutableMapType):
            self._validate_hashable_key_type(
                "MutableMap", "key", type_.key_type, location
            )
        elif isinstance(type_, SetType):
            self._validate_hashable_key_type(
                "Set", "element", type_.element_type, location
            )

        parts = type_children(type_)
        if parts is None:
            return
        children, _rebuild = parts
        for child in children:
            self._validate_keyed_collection_type(child, location)

    @contextmanager
    def _allow_trait_self_type(self) -> Iterator[None]:
        """Temporarily allow `Self` while resolving trait method signatures."""
        self._trait_self_type_depth += 1
        self._resolved_type_cache.clear()
        try:
            yield
        finally:
            self._trait_self_type_depth -= 1
            self._resolved_type_cache.clear()

    def check_program(
        self,
        program: Program,
        modules: Mapping[str, Union[Program, _ModuleImportSummary]] | None = None,
        *,
        is_entrypoint: bool = True,
        declared_entrypoint: bool = True,
        module_name: str | None = None,
    ) -> None:
        """
        Type check a complete program.

        Args:
            program: The main program AST.
            modules: Optional map of module names to parsed Program ASTs or
                precomputed import summaries.
            declared_entrypoint: False for an entrypoint that no manifest names.
                Its project may be a library, which needs no app lifecycle.
            module_name: Defining module of this program in a project graph.

        Raises:
            TypeError: If any type errors are found
        """
        self.errors = []
        self._open_pattern_errors = []
        self._reported_open_types.clear()
        self.effects_settled = False
        self._resolved_type_cache.clear()
        self._unit_owned_names.clear()
        self._write_classifications.clear()

        self._imports = [
            defn for defn in program.definitions if isinstance(defn, ImportStatement)
        ]
        self._imported_module_names = {
            module_display_name(defn.module_name): defn.alias
            for defn in self._imports
            if defn.items is None
        }
        self._import_summaries = {}
        self._lost_names.clear()
        self._rejected_impls.clear()
        self._lost_impls.clear()
        self._awaits.clear()

        # Resolve imports: load type defs and function sigs from modules
        import_summaries: dict[str, _ModuleImportSummary] = {}
        if modules is not None:
            resolved: set[str] = set()
            for defn in program.definitions:
                if isinstance(defn, ImportStatement):
                    try:
                        self._resolve_import(defn, modules, resolved, import_summaries)
                    except TypeError as error:
                        self._note_failed_import(defn, error)
        self._import_summaries = import_summaries
        self._ambiguous_imported_names = self._find_ambiguous_imported_names(
            program, modules, import_summaries
        )

        # Detect app mode: init/update/render present without main
        func_names = {d.name for d in program.definitions if isinstance(d, FunctionDef)}
        self._is_app_mode = {"init", "update", "render"}.issubset(
            func_names
        ) and "main" not in func_names

        type_defs = [defn for defn in program.definitions if isinstance(defn, TypeDef)]
        type_aliases = [
            defn for defn in program.definitions if isinstance(defn, TypeAlias)
        ]
        function_defs = [
            defn for defn in program.definitions if isinstance(defn, FunctionDef)
        ]
        self._validate_exported_type_surface(
            type_aliases,
            type_defs,
            function_defs,
            has_exports=self._program_has_explicit_exports(program),
        )

        self._validate_type_definition_names(program)

        # First pass: collect type aliases, type definitions, and trait definitions
        with self._with_declared_type_defs(type_defs, module_name):
            for defn in type_aliases:
                self._collect_type_alias(defn)
            for defn in type_defs:
                self._collect_type_def(defn)
            self._refresh_type_def_variance(
                {
                    defn.name: self.type_defs[defn.name]
                    for defn in type_defs
                    if defn.name in self.type_defs
                }
            )
            self._validate_type_aliases(type_aliases)
        for defn in program.definitions:
            if isinstance(defn, TraitDef):
                self._collect_trait_def(defn)

        # Module constants bind before any function body is checked, so a
        # function can refer to one no matter where it appears in the file.
        self._module_constants = {}
        for defn in program.definitions:
            if isinstance(defn, ModuleConstant):
                self._check_module_constant(defn)

        # Second pass: collect function signatures and process impl blocks.
        # Keep the first signature when a name is repeated so later passes do
        # not silently type-check calls against whichever definition happened
        # to appear last.
        seen_function_names: set[str] = set()
        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                if defn.name in seen_function_names:
                    self._error(
                        f"Duplicate function definition: '{defn.name}'",
                        defn.location,
                        ErrorCode.TYPE_DUPLICATE_DEFINITION,
                    )
                    continue
                if defn.name in self._module_constants:
                    self._error(
                        f"Function '{defn.name}' conflicts with the module "
                        f"constant of the same name",
                        defn.location,
                        ErrorCode.TYPE_DUPLICATE_DEFINITION,
                    )
                    continue
                seen_function_names.add(defn.name)
                self._collect_function_sig(defn)
        for defn in program.definitions:
            if isinstance(defn, ImplDef):
                self._check_impl_def(defn)

        if is_entrypoint:
            if declared_entrypoint:
                self._validate_browser_entrypoint_lifecycle(program)
            self._validate_entrypoint_main(program)

        # Collect function names tested by test blocks so they can be
        # exempted from the example requirement.
        self._tested_by_block: set[str] = set()
        for defn in program.definitions:
            if isinstance(defn, TestBlock):
                self._collect_tested_names(defn.body)

        for defn in program.definitions:
            if isinstance(defn, TraitDef):
                with self._allow_trait_self_type():
                    for sig in defn.methods:
                        self._check_parameter_defaults(sig.params)

        # Third pass: check type field defaults and function bodies before final effect validation.
        self._check_type_def_defaults(program, validate_effects=False)
        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                self._check_function_def(
                    defn, update_signature=False, validate_effects=False
                )
        for defn in program.definitions:
            if isinstance(defn, ImplDef) and id(defn) not in self._rejected_impls:
                for method in defn.methods:
                    self._check_function_def(
                        method,
                        update_signature=False,
                        validate_effects=False,
                        is_impl_method=True,
                    )

        if not self.errors:
            self._record_bound_calls(function_defs)
            self._stabilize_function_effects(program)
            self.effects_settled = True

            self._check_type_def_defaults(program, validate_effects=True)
            for defn in program.definitions:
                if isinstance(defn, FunctionDef):
                    self._check_function_def(defn)
            for defn in program.definitions:
                if isinstance(defn, ImplDef):
                    for method in defn.methods:
                        self._check_function_def(
                            method, update_signature=False, is_impl_method=True
                        )

        # Fourth pass: check test blocks
        for defn in program.definitions:
            if isinstance(defn, TestBlock):
                self._check_test_block(defn)

        self._check_generic_value_refs()
        self._settle_typed_json_calls()
        self._dedupe_errors()

        if self.errors:
            if len(self.errors) == 1:
                raise self.errors[0]
            raise TypeErrors(self.errors)

    def check_project_graph(
        self, dep_graph, *, retain_module_checkers: bool = False
    ) -> dict[str, Program]:
        """Typecheck all modules in a DependencyGraph in topological order.

        Returns a dict of module_name -> parsed program AST, all typechecked.
        Type info carries across module boundaries: only exported symbols
        (or all symbols if no exports) from earlier modules are available.

        With *retain_module_checkers* (or ``binding_types``), each module's
        checker is kept in ``module_checkers``, so a tool can read that
        module's resolved types afterwards (property checks, proposal 0017).
        """
        checked: dict[str, Program] = {}
        module_summaries: dict[str, _ModuleImportSummary] = {}

        project_policy = (
            self._example_policy
            if self._example_policy_explicit
            else getattr(dep_graph.project, "example_policy", self._example_policy)
        )

        def check_module(mod_name: str) -> None:
            program = dep_graph.parsed[mod_name]
            resolved_file = dep_graph.file_map.get(mod_name)
            # Each module gets a fresh TypeChecker; import resolution
            # via _resolve_import applies export visibility filtering.
            mod_checker = TypeChecker(
                target_profile=self._target_profile,
                example_policy=module_example_policy(
                    project_policy,
                    resolved_file.example_policy if resolved_file else None,
                ),
            )
            if self.binding_types is not None:
                mod_checker.binding_types = []
            if self.binding_types is not None or retain_module_checkers:
                self.module_checkers[mod_name] = mod_checker
            mod_checker.check_program(
                program,
                # Even empty: the first module's own imports must still resolve.
                modules=module_summaries,
                is_entrypoint=mod_name == dep_graph.start_module,
                declared_entrypoint=dep_graph.project.entrypoint is not None,
                module_name=mod_name,
            )
            checked[mod_name] = program
            module_summaries[mod_name] = mod_checker._build_module_import_summary(
                program, mod_name
            )

        check_each_module(
            dep_graph.sorted_modules,
            dep_graph.edges,
            check_module,
            from_file=dep_graph.from_file,
        )
        return checked

    def _validate_entrypoint_main(self, program: Program) -> None:
        """Validate the host's implicit zero-argument call to main."""
        main_def = find_entrypoint_main(program)
        if main_def is None:
            return
        self._check_implicit_extern_call(main_def)
        if not main_def.params:
            return
        self._error(
            "The entrypoint `main` must take no parameters; it is called as "
            "`main()`. Read command-line arguments with `cli_args()` instead",
            main_def.location,
            ErrorCode.TYPE_WRONG_ARITY,
        )

    def _validate_browser_entrypoint_lifecycle(self, program: Program) -> None:
        """Reject stale or partial browser app lifecycles on entrypoints."""
        if self._target_profile is None or self._target_profile.target != "browser":
            return

        func_defs = {
            defn.name: defn
            for defn in program.definitions
            if isinstance(defn, FunctionDef)
        }
        if "main" in func_defs:
            return

        func_names = set(func_defs)
        lifecycle_names = {"init", "update", "render"}
        stale_names = {"init_model", "view"}
        hinted_names = func_names & (lifecycle_names | stale_names)
        if not hinted_names:
            return

        if "init_model" in func_defs:
            self._error(
                "Browser apps without `main()` must use `init()` instead of the "
                "stale `init_model()` lifecycle name",
                func_defs["init_model"].location,
            )
            return

        if "view" in func_defs and "render" not in func_defs:
            self._error(
                "Browser apps without `main()` must use `render(model) -> Unit` "
                "instead of the stale `view(...)` lifecycle function",
                func_defs["view"].location,
            )
            return

        missing = sorted(lifecycle_names - func_names)
        if missing:
            missing_text = ", ".join(f"`{name}`" for name in missing)
            self._error(
                "Browser apps without `main()` must define the canonical "
                "`init()`, `update(model, dt: Float)`, and `render(model) -> Unit` "
                f"lifecycle; missing {missing_text}",
                program.location,
            )
            return

        init_def = func_defs["init"]
        update_def = func_defs["update"]
        render_def = func_defs["render"]

        for callback in (init_def, update_def, render_def):
            self._check_implicit_extern_call(callback)

        if init_def.params:
            self._error(
                "Browser `init()` must not take parameters",
                init_def.location,
            )
            return

        if len(update_def.params) != 2:
            self._error(
                "Browser `update()` must have signature "
                "`update(model, dt: Float) -> Model`",
                update_def.location,
            )
            return

        update_dt_type = self._resolve_type(update_def.params[1].param_type)
        if not self._types_strictly_compatible(_FLOAT_TYPE, update_dt_type):
            self._error(
                "Browser `update()` must have signature "
                "`update(model, dt: Float) -> Model`",
                update_def.params[1].location,
            )
            return

        if len(render_def.params) != 1:
            self._error(
                "Browser `render()` must have signature `render(model) -> Unit`",
                render_def.location,
            )
            return

        render_return_type = self._resolve_type(render_def.return_type)
        if not self._types_strictly_compatible(_UNIT_TYPE, render_return_type):
            self._error(
                "Browser `render()` must have signature `render(model) -> Unit`",
                render_def.location,
            )
            return

    def _note_failed_import(self, defn: ImportStatement, error: TypeError) -> None:
        """Report an import that fails and keep the names it would bind.

        A use of one of them reports nothing further. ``*`` stands for the
        functions, types and constructors of a module imported whole.
        """
        self.errors.append(error)
        for item in defn.items or ():
            self._lost_names.add(item.alias or item.name)
        if defn.items is None:
            self._lost_names.add(defn.alias or module_display_name(defn.module_name))
            if defn.alias is None:
                self._lost_names.add("*")

    def _is_lost(self, name: str) -> bool:
        """Whether the unknown ``name`` is only unknown because of a reported error."""
        return name in self._lost_names or "*" in self._lost_names

    def _resolve_import(
        self,
        import_stmt: ImportStatement,
        modules: Mapping[str, Union[Program, _ModuleImportSummary]],
        resolved: set[str],
        import_summaries: dict[str, _ModuleImportSummary],
        *,
        direct: bool = True,
    ) -> None:
        """Resolve an import statement by loading module definitions.

        A *direct* import is one the program being checked wrote. The modules
        it imports in turn are loaded only for the types their exports
        mention: the names they define stay out of this program's scope, as
        every backend keeps them out at run time.
        """
        name = import_stmt.module_name
        if name in resolved:
            if name in import_summaries:
                self._apply_module_import_summary(
                    module_name=name,
                    import_stmt=import_stmt,
                    summary=import_summaries[name],
                    direct=direct,
                )
            return  # Already imported
        if name not in modules:
            raise TypeError(
                f"Unknown module: '{module_display_name(name)}'",
                import_stmt.location,
            )

        resolved.add(name)
        mod_entry = modules[name]

        if isinstance(mod_entry, _ModuleImportSummary):
            for nested_import in mod_entry.imports:
                imported_name = nested_import.module_name
                if imported_name == name:
                    raise TypeError(
                        "Circular import detected: module "
                        f"'{module_display_name(name)}' imports itself",
                        nested_import.location,
                    )
                if imported_name not in modules:
                    raise TypeError(
                        f"Unknown module: '{module_display_name(imported_name)}'",
                        nested_import.location,
                    )
                self._resolve_import(
                    nested_import, modules, resolved, import_summaries, direct=False
                )
            import_summaries[name] = mod_entry
            self._apply_module_import_summary(
                module_name=name,
                import_stmt=import_stmt,
                summary=mod_entry,
                direct=direct,
            )
            return

        mod_program = mod_entry

        # Check for circular imports: if a module also imports, resolve recursively
        for defn in mod_program.definitions:
            if isinstance(defn, ImportStatement):
                if defn.module_name == name:
                    raise TypeError(
                        "Circular import detected: module "
                        f"'{module_display_name(name)}' imports itself",
                        defn.location,
                    )
                self._resolve_import(
                    defn, modules, resolved, import_summaries, direct=False
                )

        self._validate_type_definition_names(mod_program)
        for defn in mod_program.definitions:
            if isinstance(defn, ImplDef):
                self._validate_impl_method_names(defn)

        # Resolve exported signatures in the module's scope, never in the
        # importer's scope: sibling imports can independently define Item.
        checker = TypeChecker(target_profile=self._target_profile)
        dependencies: set[str] = set()
        applied: dict[str, _ModuleImportSummary] = {}
        for item in mod_program.definitions:
            if isinstance(item, ImportStatement):
                checker._resolve_import(item, import_summaries, dependencies, applied)
        for item in mod_program.definitions:
            if isinstance(item, TypeAlias):
                checker._collect_type_alias(item)
        checker._import_summaries = applied

        module_type_defs = [
            d for d in mod_program.definitions if isinstance(d, TypeDef)
        ]
        with checker._with_declared_type_defs(module_type_defs, name):
            checker._validate_type_aliases(
                item for item in mod_program.definitions if isinstance(item, TypeAlias)
            )
            summary = checker._build_module_import_summary(mod_program, name)
        self.errors.extend(checker.errors)
        import_summaries[name] = summary
        self._apply_module_import_summary(
            module_name=name,
            import_stmt=import_stmt,
            summary=summary,
            direct=direct,
        )

    def _find_ambiguous_imported_names(
        self,
        program: Program,
        modules: Mapping[str, Union[Program, _ModuleImportSummary]] | None,
        import_summaries: Mapping[str, _ModuleImportSummary] | None = None,
    ) -> dict[str, tuple[str, ...]]:
        """Map each name unaliased imports give to two functions to those.

        The functions are named as an importer qualifies them, ``Module.name``.
        One function reached by two paths is not ambiguous.

        The compilers drop such a name from the importer's unqualified scope
        (``Compiler.compile_project``), so a bare use must be rejected here
        and qualified as ``Module.name`` instead (#132).  A local definition
        or module constant of the same name wins over every import, and so
        does a local trait method, whose dispatcher the compilers emit in
        place of the dropped imports.
        """
        if not modules:
            return {}
        local_names = {
            defn.name
            for defn in program.definitions
            if isinstance(defn, (FunctionDef, ModuleConstant))
        }
        for defn in program.definitions:
            if isinstance(defn, (TraitDef, ImplDef)):
                local_names.update(method.name for method in defn.methods)
        sources: dict[str, dict[tuple[str, str], str]] = {}
        for defn in program.definitions:
            if not isinstance(defn, ImportStatement) or defn.alias:
                continue
            summary = (
                import_summaries.get(defn.module_name)
                if import_summaries is not None
                else None
            )
            entry = summary if summary is not None else modules.get(defn.module_name)
            if entry is None:
                continue
            if defn.items is not None:
                if isinstance(entry, _ModuleImportSummary):
                    names = [
                        (item.local_name, item.name)
                        for item in defn.items
                        if item.name in entry.module_param_names
                    ]
                else:
                    has_exports = self._program_has_explicit_exports(entry)
                    exported_funcs = {
                        fn.name
                        for fn in entry.definitions
                        if isinstance(fn, FunctionDef)
                        and (fn.exported or not has_exports)
                    }
                    names = [
                        (item.local_name, item.name)
                        for item in defn.items
                        if item.name in exported_funcs
                    ]
            elif isinstance(entry, _ModuleImportSummary):
                names = [(name, name) for name in entry.functions]
            else:
                has_exports = self._program_has_explicit_exports(entry)
                names = [
                    (item.name, item.name)
                    for item in entry.definitions
                    if isinstance(item, FunctionDef)
                    and (item.exported or not has_exports)
                    and binds_unqualified(entry, item.name)
                ]
            origins = (
                entry.function_origins
                if isinstance(entry, _ModuleImportSummary)
                else {}
            )
            for name, exported in names:
                if name in local_names:
                    continue
                origin = origins.get(exported, (defn.module_name, exported))
                sources.setdefault(name, {}).setdefault(
                    origin, f"{module_display_name(defn.module_name)}.{exported}"
                )
        return {
            name: tuple(owners.values())
            for name, owners in sources.items()
            if len(owners) > 1
        }

    @staticmethod
    def _ambiguous_reexport_message(
        name: str, module: str, sources: tuple[tuple[str, str], ...]
    ) -> str:
        original = sources[0][1]
        item = name if original == name else f"{original} as {name}"
        origins = [module_display_name(source) for source, _name in sources]
        return (
            f"'{name}' is ambiguous: {module_display_name(module)} re-exports it "
            f"from {' and '.join(origins)}. Import it "
            f"from one of them, as in `import {origins[0]} ({item})`"
        )

    def _reject_ambiguous_reexport_use(
        self, name: str, env: TypeEnv, location: SourceLocation
    ) -> bool:
        """Report a bare use of a name one imported module gives two meanings."""
        message = self._ambiguous_reexports.get(name)
        if (
            message is None
            or name in self.trait_methods
            or env.binding_scope(name) is not self.global_env
        ):
            return False
        self._error(message, location, ErrorCode.TYPE_UNDEFINED_FUNC)
        return True

    def _reject_ambiguous_import_use(
        self, name: str, env: TypeEnv, location: SourceLocation
    ) -> bool:
        """Report a bare use of a name two imported modules export."""
        owners = self._ambiguous_imported_names.get(name)
        if not owners:
            return self._reject_ambiguous_reexport_use(name, env, location)
        scope: TypeEnv | None = env
        while scope is not None and name not in scope.bindings:
            scope = scope.parent
        if scope is not self.global_env:
            return False  # A local binding shadows the imports.
        sources: list[tuple[str, str]] = []
        qualified: list[str] = []
        rename = ""
        for owner in owners:
            module, _, exported = owner.rpartition(".")
            written = module_display_name(module)
            sources.append((written, exported))
            if module in self._imported_module_names:
                namespace = self._imported_module_names[module] or written
                qualified.append(f"{namespace}.{exported}")
            else:
                # `import A (f)` does not make `A.f` a name.
                rename = f", as in `import {written} ({exported} as other_name)`"
        if all(exported == name for _module, exported in sources):
            described = [module for module, _exported in sources]
            relation = "is exported by"
        else:
            described = [f"{module}.{exported}" for module, exported in sources]
            relation = "stands for"
        if not qualified:
            advice = f"Import one of them under another name{rename}"
        else:
            advice = f"Qualify it as {' or '.join(qualified)}"
            if rename or relation == "stands for":
                advice += f", or import it under another name{rename}"
        described_text = (
            f"both {described[0]} and {described[1]}"
            if len(described) == 2
            else ", ".join(described)
        )
        self._error(
            f"'{name}' is ambiguous: it {relation} {described_text}. {advice}",
            location,
            ErrorCode.TYPE_UNDEFINED_FUNC,
        )
        return True

    @staticmethod
    def _program_has_explicit_exports(program: Program) -> bool:
        """Return True when a module uses explicit export markers."""
        return any(
            isinstance(defn, (FunctionDef, TypeAlias, TypeDef, ImportStatement))
            and defn.exported
            for defn in program.definitions
        )

    def _build_module_import_summary(
        self, program: Program, module_name: str
    ) -> _ModuleImportSummary:
        """Precompute the import-facing shape of a checked module."""
        has_exports = self._program_has_explicit_exports(program)
        imports: list[ImportStatement] = []
        type_aliases: dict[str, tuple[list[str], Type]] = {}
        type_defs: dict[str, TypeDefInfo] = {}
        type_def_locations: dict[str, SourceLocation] = {}
        functions: dict[str, FuncType] = {}
        func_param_names: dict[str, list[str]] = {}
        func_default_counts: dict[str, int] = {}
        module_symbols: dict[str, Type] = {}
        module_param_names: dict[str, list[str]] = {}
        module_default_counts: dict[str, int] = {}
        function_origins: dict[str, tuple[str, str]] = {}
        generic_functions: dict[str, GenericSignature] = {}
        private_names: set[str] = set()
        reexported_constructors: dict[str, tuple[str, str, TypeDefInfo]] = {}
        function_sources: dict[str, tuple[str, str]] = {}
        ambiguous_functions: dict[str, tuple[tuple[str, str], ...]] = {}

        def note_reexported_function(
            exported: str, source: str, src: _ModuleImportSummary, name: str
        ) -> None:
            """Record where a re-exported function is defined."""
            origin = src.function_origins.get(name, (source, name))
            known = function_origins.setdefault(exported, origin)
            first = function_sources.setdefault(exported, (source, name))
            if name in src.ambiguous_functions:
                ambiguous_functions[exported] = src.ambiguous_functions[name]
            elif known != origin:
                sources = ambiguous_functions.get(exported, (first,))
                if (source, name) not in sources:
                    sources = (*sources, (source, name))
                ambiguous_functions[exported] = sources

        module_type_defs = [
            defn for defn in program.definitions if isinstance(defn, TypeDef)
        ]
        module_aliases = [
            defn for defn in program.definitions if isinstance(defn, TypeAlias)
        ]
        module_functions = [
            defn for defn in program.definitions if isinstance(defn, FunctionDef)
        ]
        self._validate_exported_type_surface(
            module_aliases,
            module_type_defs,
            module_functions,
            has_exports=has_exports,
        )

        with self._with_declared_type_defs(module_type_defs, module_name):
            # The module's own definitions win over its re-exports, wherever
            # they are written.
            for defn in sorted(
                program.definitions, key=lambda d: not isinstance(d, ImportStatement)
            ):
                if isinstance(defn, ImportStatement):
                    imports.append(defn)
                    if not defn.exported:
                        continue
                    src = self._import_summaries.get(defn.module_name)
                    if src is None:
                        continue
                    if defn.items is None:
                        for alias_name, alias_val in src.type_aliases.items():
                            type_aliases[alias_name] = alias_val
                        for tname, tinfo in src.type_defs.items():
                            type_defs[tname] = tinfo
                            type_def_locations[tname] = src.type_def_locations[tname]
                        for rname, rval in src.reexported_constructors.items():
                            reexported_constructors[rname] = rval
                        for fname, ftype in src.functions.items():
                            functions[fname] = ftype
                            func_param_names[fname] = list(src.func_param_names[fname])
                            if fname in src.func_default_counts:
                                func_default_counts[fname] = src.func_default_counts[
                                    fname
                                ]
                        for sname, stype in src.module_symbols.items():
                            module_symbols[sname] = stype
                        for pname, pnames in src.module_param_names.items():
                            module_param_names[pname] = list(pnames)
                            note_reexported_function(
                                pname, defn.module_name, src, pname
                            )
                        for dname, dcount in src.module_default_counts.items():
                            module_default_counts[dname] = dcount
                        function_origins.update(src.function_origins)
                        for gname, gsig in src.generic_functions.items():
                            generic_functions[gname] = dataclasses.replace(
                                gsig, module=gsig.module or defn.module_name
                            )
                    else:
                        for item in defn.items:
                            orig = item.name
                            exp = item.local_name
                            if orig in src.module_param_names:
                                note_reexported_function(
                                    exp, defn.module_name, src, orig
                                )
                                fn_type = cast(FuncType, src.module_symbols[orig])
                                functions[exp] = fn_type
                                func_param_names[exp] = list(
                                    src.module_param_names[orig]
                                )
                                module_symbols[exp] = fn_type
                                module_param_names[exp] = list(
                                    src.module_param_names[orig]
                                )
                                function_origins[exp] = src.function_origins[orig]
                                if orig in src.module_default_counts:
                                    func_default_counts[exp] = (
                                        src.module_default_counts[orig]
                                    )
                                    module_default_counts[exp] = (
                                        src.module_default_counts[orig]
                                    )
                                if orig in src.generic_functions:
                                    gsig = src.generic_functions[orig]
                                    generic_functions[exp] = dataclasses.replace(
                                        gsig, module=gsig.module or defn.module_name
                                    )
                            elif orig in src.type_defs:
                                tinfo = src.type_defs[orig]
                                if item.alias is None:
                                    type_defs[orig] = tinfo
                                    type_def_locations[orig] = src.type_def_locations[
                                        orig
                                    ]
                                    for vname in tinfo.variants:
                                        if vname in src.module_symbols:
                                            module_symbols[vname] = src.module_symbols[
                                                vname
                                            ]
                                else:
                                    type_aliases[exp] = (
                                        list(tinfo.type_params),
                                        UserType(
                                            tinfo.name,
                                            tuple(
                                                TypeVar(p) for p in tinfo.type_params
                                            ),
                                            tinfo.json_constructor_scope,
                                        ),
                                    )
                                    if (
                                        orig in tinfo.variants
                                        and orig in src.module_symbols
                                    ):
                                        module_symbols[exp] = src.module_symbols[orig]
                                        reexported_constructors[exp] = (
                                            tinfo.name,
                                            orig,
                                            tinfo,
                                        )
                            elif orig in src.type_aliases:
                                type_aliases[exp] = src.type_aliases[orig]
                                if orig in src.reexported_constructors:
                                    tname, orig_ctor, tinfo = (
                                        src.reexported_constructors[orig]
                                    )
                                    module_symbols[exp] = src.module_symbols[orig]
                                    reexported_constructors[exp] = (
                                        tname,
                                        orig_ctor,
                                        tinfo,
                                    )
                            elif orig in src.reexported_constructors:
                                tname, orig_ctor, tinfo = src.reexported_constructors[
                                    orig
                                ]
                                module_symbols[exp] = src.module_symbols[orig]
                                reexported_constructors[exp] = (
                                    tname,
                                    orig_ctor,
                                    tinfo,
                                )
                            elif orig in src.module_symbols:
                                owner = self._find_constructor_owner(src, orig)
                                if owner is not None:
                                    module_symbols[exp] = src.module_symbols[orig]
                                    reexported_constructors[exp] = (
                                        owner.name,
                                        orig,
                                        owner,
                                    )
                elif isinstance(defn, TypeAlias):
                    if has_exports and not defn.exported:
                        private_names.add(defn.name)
                        continue
                    type_aliases[defn.name] = (
                        list(defn.type_params),
                        self._resolve_type(defn.target_type, defn.type_params),
                    )
                elif isinstance(defn, TypeDef):
                    if has_exports and not defn.exported:
                        private_names.add(defn.name)
                        for variant in defn.variants:
                            private_names.add(variant.name)
                        continue
                    type_aliases.pop(defn.name, None)
                    type_defs[defn.name] = self._build_type_def_info(defn)
                    type_def_locations[defn.name] = defn.location
                    for variant in defn.variants:
                        reexported_constructors.pop(variant.name, None)
                        fields = []
                        for field_name, field_type in variant.fields:
                            fields.append(
                                (
                                    field_name,
                                    self._resolve_type(field_type, defn.type_params),
                                )
                            )
                        module_symbols[variant.name] = FuncType(
                            tuple(field_type for _, field_type in fields),
                            UserType(
                                defn.name,
                                tuple(TypeVar(p) for p in defn.type_params),
                                defn._json_constructor_scope,
                            ),
                        )
                elif isinstance(defn, FunctionDef):
                    if has_exports and not defn.exported:
                        private_names.add(defn.name)
                        continue
                    func_type, param_names, num_defaults = (
                        self._function_signature_from_def(defn)
                    )
                    func_type = self._with_settled_effects(defn, func_type)
                    if binds_unqualified(program, defn.name):
                        functions[defn.name] = func_type
                    func_param_names[defn.name] = param_names
                    func_default_counts[defn.name] = num_defaults
                    module_default_counts[defn.name] = num_defaults
                    module_symbols[defn.name] = func_type
                    module_param_names[defn.name] = param_names
                    function_origins[defn.name] = (module_name, defn.name)
                    ambiguous_functions.pop(defn.name, None)
                    generic_functions.pop(defn.name, None)
                    generic = self._generic_signature(defn, None)
                    if generic is not None:
                        generic_functions[defn.name] = self._with_bound_calls(
                            generic, module_name
                        )
            type_scopes = {
                name: info.json_constructor_scope
                for name, info in self.type_defs.items()
            }
            for type_def in module_type_defs:
                type_scopes[type_def.name] = type_def._json_constructor_scope
            impls = {
                (defn.trait_name, defn.target_type, type_scopes[defn.target_type]): (
                    self._impl_method_types(defn)
                )
                for defn in program.definitions
                if isinstance(defn, ImplDef) and defn.target_type in type_scopes
            }
            with self._allow_trait_self_type():
                traits = {
                    defn.name: self._method_types(defn.methods)
                    for defn in program.definitions
                    if isinstance(defn, TraitDef)
                }
        self._refresh_type_def_variance(type_defs)

        return _ModuleImportSummary(
            imports=tuple(imports),
            type_aliases=type_aliases,
            type_defs=type_defs,
            type_def_locations=type_def_locations,
            functions=functions,
            func_param_names=func_param_names,
            func_default_counts=func_default_counts,
            module_symbols=module_symbols,
            module_param_names=module_param_names,
            module_default_counts=module_default_counts,
            function_origins=function_origins,
            generic_functions=generic_functions,
            private_names=frozenset(private_names),
            reexported_constructors=reexported_constructors,
            ambiguous_functions=ambiguous_functions,
            traits=traits,
            impls=impls,
        )

    def _method_types(
        self, methods: Iterable[FunctionDef | TraitMethodSig]
    ) -> dict[str, FuncType]:
        """The type of each method of a trait or impl."""
        return {
            method.name: FuncType(
                tuple(self._resolve_type(p.param_type) for p in method.params),
                self._resolve_type(method.return_type),
            )
            for method in methods
        }

    def _with_bound_calls(
        self, generic: GenericSignature, module_name: str
    ) -> GenericSignature:
        """*generic*, a function of the module *module_name*, with its bound calls."""
        if not self.effects_settled:
            return generic
        calls = self._generic_functions[generic.name].bound_calls
        return dataclasses.replace(
            generic,
            bound_calls=tuple(
                dataclasses.replace(call, module=call.module or module_name)
                for call in calls
            ),
        )

    def _impl_method_types(self, impl: ImplDef) -> dict[str, FuncType]:
        """The type of each method of *impl*, with its settled effects if any."""
        settled = self.impl_registry.get((impl.trait_name, impl.target_type))
        if self.effects_settled and settled is not None:
            return settled
        return self._method_types(impl.methods)

    @staticmethod
    def _find_constructor_owner(
        summary: _ModuleImportSummary, ctor_name: str
    ) -> TypeDefInfo | None:
        """Find the exported TypeDefInfo owning *ctor_name* in *summary*."""
        for info in summary.type_defs.values():
            if ctor_name in info.variants:
                return info
        return None

    def _register_imported_constructor(
        self,
        local_name: str,
        orig_ctor: str,
        type_info: TypeDefInfo,
        location: SourceLocation,
    ) -> None:
        """Register a selectively imported or aliased constructor."""
        self._scoped_type_defs[type_info.json_constructor_scope] = type_info
        self.type_defs.setdefault(type_info.name, type_info)
        self._bind_constructor(
            local_name,
            _ConstructorBinding(type_info, orig_ctor, with_type=False),
            location,
        )

    def _bind_constructor(
        self, name: str, binding: _ConstructorBinding, location: SourceLocation
    ) -> None:
        """Give constructor *name* its meaning, which must be its only one."""
        existing = self._constructors.get(name)
        if (
            existing is not None
            and (
                existing.name != binding.name
                or not _same_type_def(existing.owner, binding.owner)
            )
            # An import replaces what would hide it as a later definition.
            and not (
                _is_prompt_type(existing.owner)
                and (binding.name != name or existing.owner.name == binding.owner.name)
            )
        ):
            owner = existing.owner
            module = owner.json_constructor_scope.rpartition(".")[0]
            self._error(
                f"Constructor '{name}' is already defined by type '{owner.name}'"
                + (
                    f" of {describe_module(module)}"
                    if module and owner.name == binding.owner.name
                    else ""
                ),
                location,
                ErrorCode.TYPE_DUPLICATE_DEFINITION,
            )
        self._constructors[name] = binding

    def _replace_prompt_type(self, name: str) -> None:
        """Drop the type or alias *name* of the prompt, which an import redefines.

        The REPL checks every input with one checker, so an import can follow
        a definition there, and the later of the two wins.
        """
        alias = self.type_aliases.get(name)
        if alias is not None and isinstance(alias[1], TypeAnnotation):
            del self.type_aliases[name]
        info = self.type_defs.get(name)
        if info is None or not _is_prompt_type(info):
            return
        del self.type_defs[name]
        for constructor, bound in list(self._constructors.items()):
            if _same_type_def(bound.owner, info):
                del self._constructors[constructor]
        for key in [key for key in self.impl_registry if key[1] == name]:
            del self.impl_registry[key]

    def _refresh_imported_types(
        self, module_name: str, summary: _ModuleImportSummary
    ) -> None:
        """Bring the types of an earlier REPL import up to date.

        *summary* is the module as it is now, which may have been edited since
        an earlier input imported it.
        """
        previous = self._module_summaries.get(module_name)
        if previous is None or previous is summary:
            return
        for name, (_params, target) in previous.type_aliases.items():
            alias = self.type_aliases.get(name)
            if name in summary.type_defs and alias and alias[1] is target:
                del self.type_aliases[name]
        for name, bound in list(self._constructors.items()):
            owner = previous.type_defs.get(bound.owner.name)
            if owner is None or not _same_type_def(owner, bound.owner):
                continue
            current = summary.type_defs.get(owner.name)
            if current is None or bound.name not in current.variants:
                del self._constructors[name]
            else:
                self._constructors[name] = dataclasses.replace(bound, owner=current)

    def _apply_module_import_summary(
        self,
        module_name: str,
        import_stmt: ImportStatement,
        summary: _ModuleImportSummary,
        *,
        direct: bool = True,
    ) -> None:
        """Merge a precomputed module summary into the current checker.

        An indirect import binds no names. It only makes its type definitions
        known, for the values that reach this program (see ``_resolve_import``).
        """
        self._refresh_imported_types(module_name, summary)
        self._module_summaries[module_name] = summary
        for info in summary.type_defs.values():
            self._scoped_type_defs[info.json_constructor_scope] = info
        for _tname, _orig_ctor, info in summary.reexported_constructors.values():
            self._scoped_type_defs[info.json_constructor_scope] = info

        if not direct:
            return

        if import_stmt.items is not None:
            for item in import_stmt.items:
                self._apply_selective_import_item(
                    module_name, item, summary, import_stmt.location
                )
            return

        alias = import_stmt.alias
        if alias is None:
            for name in {*summary.type_aliases, *summary.type_defs}:
                self._replace_prompt_type(name)
            for alias_name, alias_info in summary.type_aliases.items():
                self.type_aliases[alias_name] = (list(alias_info[0]), alias_info[1])
            for type_name, type_info in summary.type_defs.items():
                self._register_type_def_info(
                    type_info, summary.type_def_locations[type_name]
                )
            for ctor_name, (
                _tname,
                orig_ctor,
                type_info,
            ) in summary.reexported_constructors.items():
                self._register_imported_constructor(
                    ctor_name, orig_ctor, type_info, import_stmt.location
                )
            for func_name, func_type in summary.functions.items():
                generic = summary.generic_functions.get(func_name)
                self._register_function_signature(
                    func_name,
                    func_type,
                    summary.func_param_names[func_name],
                    summary.func_default_counts.get(func_name, 0),
                    generic=(
                        None
                        if generic is None
                        else dataclasses.replace(
                            generic, module=generic.module or module_name
                        )
                    ),
                )
                sources = summary.ambiguous_functions.get(func_name)
                if sources is not None:
                    self._ambiguous_reexports[func_name] = (
                        self._ambiguous_reexport_message(
                            func_name, module_name, sources
                        )
                    )

        ns_name = alias or module_name
        self._module_generic_functions[ns_name] = {
            func_name: dataclasses.replace(
                generic, module=generic.module or module_name
            )
            for func_name, generic in summary.generic_functions.items()
        }
        self._module_exports[ns_name] = dict(summary.module_symbols)
        self._module_param_names[ns_name] = {
            name: list(param_names)
            for name, param_names in summary.module_param_names.items()
        }
        self._module_default_counts[ns_name] = dict(summary.module_default_counts)
        self._module_ambiguous_names[ns_name] = {
            name: self._ambiguous_reexport_message(name, module_name, sources)
            for name, sources in summary.ambiguous_functions.items()
        }
        self.global_env.bind(ns_name, ModuleType(module_name))

    def _apply_selective_import_item(
        self,
        module_name: str,
        item: ImportItem,
        summary: _ModuleImportSummary,
        fallback_location: SourceLocation,
    ) -> None:
        """Bind a single selectively imported item into the current module."""
        orig = item.name
        local = item.local_name
        loc = item.location or fallback_location

        if orig in summary.module_param_names:
            sources = summary.ambiguous_functions.get(orig)
            if sources is not None:
                self._error(
                    self._ambiguous_reexport_message(orig, module_name, sources),
                    loc,
                    ErrorCode.TYPE_UNDEFINED_FUNC,
                )
            generic = summary.generic_functions.get(orig)
            self._register_function_signature(
                local,
                cast(FuncType, summary.module_symbols[orig]),
                summary.module_param_names[orig],
                summary.module_default_counts.get(orig, 0),
                generic=(
                    None
                    if generic is None
                    else dataclasses.replace(
                        generic, module=generic.module or module_name
                    )
                ),
            )
            return

        if orig in summary.type_defs or orig in summary.type_aliases:
            self._replace_prompt_type(local)

        if orig in summary.type_defs:
            type_info = summary.type_defs[orig]
            if item.alias is None:
                self._register_type_def_info(
                    type_info, summary.type_def_locations[orig]
                )
            else:
                self.type_aliases[local] = (
                    list(type_info.type_params),
                    UserType(
                        type_info.name,
                        tuple(TypeVar(p) for p in type_info.type_params),
                        type_info.json_constructor_scope,
                    ),
                )
                if orig in type_info.variants:
                    self._register_imported_constructor(local, orig, type_info, loc)
            return

        if orig in summary.type_aliases:
            alias_info = summary.type_aliases[orig]
            self.type_aliases[local] = (list(alias_info[0]), alias_info[1])
            if orig in summary.reexported_constructors:
                _tname, orig_ctor, type_info = summary.reexported_constructors[orig]
                self._register_imported_constructor(local, orig_ctor, type_info, loc)
            return

        if orig in summary.reexported_constructors:
            _tname, orig_ctor, type_info = summary.reexported_constructors[orig]
            self._register_imported_constructor(local, orig_ctor, type_info, loc)
            return

        if orig in summary.module_symbols:
            owner = self._find_constructor_owner(summary, orig)
            if owner is not None:
                self._register_imported_constructor(local, orig, owner, loc)
                return

        # Its uses are not errors of their own.
        self._lost_names.add(local)
        if orig in summary.private_names:
            self._error(
                f"Symbol '{orig}' in module '{module_display_name(module_name)}' "
                "is private and not exported",
                loc,
                ErrorCode.TYPE_UNDEFINED_VAR,
            )
        else:
            self._error(
                f"Module '{module_display_name(module_name)}' does not export '{orig}'",
                loc,
                ErrorCode.TYPE_UNDEFINED_VAR,
            )

    def _reject_undeclared_methods(
        self, defn: ImplDef, trait_def: TraitDef
    ) -> Collection[str]:
        """Reject a method that the trait does not declare: no call reaches it.

        Returns the trait's methods that the impl has under another name.
        """
        declared = [sig.name for sig in trait_def.methods]
        written = {method.name for method in defn.methods}
        missing = [name for name in declared if name not in written]
        renamed: list[str] = []
        for method in defn.methods:
            if method.name in declared:
                continue
            meant = _closest_name(method.name, missing)
            hint, fixes = _rename_fixes(method.name, missing, method._name_location)
            if meant is not None and hint:
                renamed.append(meant)
            else:
                hint, fixes = (
                    (
                        " Declare it in the trait, or write it as a function outside "
                        "the impl"
                    ),
                    (),
                )
            self._error(
                f"Trait '{trait_def.name}' has no method '{method.name}', so no call "
                f"could run this one.{hint}",
                method._name_location or method.location,
                fixes=fixes,
            )
        return renamed

    def _inherit_defaults(
        self, defn: ImplDef, sig: TraitMethodSig, method: FunctionDef
    ) -> None:
        """Give the impl's *method* the default values that the trait declares.

        A caller can see only the trait's, so an impl may repeat one but have
        no other.
        """
        for declared, param in zip(sig.params[1:], method.params[1:]):
            default = declared.default_value
            if param.default_value is None:
                param.default_value = copy.deepcopy(default)
            elif default is None or not _same_source(default, param.default_value):
                where = f"'{param.name}' of method '{sig.name}'"
                self._error(
                    f"Trait '{defn.trait_name}' declares no default value for {where}, "
                    "so no call can leave it out: write the default value there"
                    if default is None
                    else f"Trait '{defn.trait_name}' declares another default value "
                    f"for {where}, and calls use that one: leave this one out",
                    param.default_value.location,
                )

    def _validate_impl_method_names(self, defn: ImplDef) -> None:
        """Reject a method defined twice in one impl block.

        Every backend dispatches to the last definition, so the earlier body
        and its examples would otherwise be silently dead.
        """
        seen: set[str] = set()
        for method in defn.methods:
            if method.name in seen:
                self._error(
                    f"Duplicate method definition: '{method.name}' in impl "
                    f"'{defn.trait_name}' for '{defn.target_type}'",
                    method.location,
                    ErrorCode.TYPE_DUPLICATE_DEFINITION,
                )
            seen.add(method.name)

    def _validate_type_definition_names(self, program: Program) -> None:
        """Reject a type that redefines a built-in or an earlier type (#139).

        The later definition would otherwise silently replace the earlier one,
        and a user ``Int`` makes ``Int`` mean two types at once.
        """
        seen: set[str] = set()
        for defn in program.definitions:
            if not isinstance(defn, (TypeDef, TypeAlias)):
                continue
            if defn.name in _RESERVED_TYPE_NAMES:
                self._error(
                    f"Type '{defn.name}' is built in and cannot be redefined",
                    defn.location,
                    ErrorCode.TYPE_DUPLICATE_DEFINITION,
                )
            elif defn.name in seen:
                self._error(
                    f"Duplicate type definition '{defn.name}'",
                    defn.location,
                    ErrorCode.TYPE_DUPLICATE_DEFINITION,
                )
            seen.add(defn.name)
            for index, name in enumerate(defn.type_params):
                if name in defn.type_params[:index]:
                    self._error(
                        f"Duplicate type parameter '{name}' in type '{defn.name}'",
                        defn.location,
                        ErrorCode.TYPE_GENERIC_PARAMS,
                    )
            if not isinstance(defn, TypeDef):
                continue
            variant_names: set[str] = set()
            for variant in defn.variants:
                if variant.name in variant_names:
                    self._error(
                        f"Duplicate constructor '{variant.name}' in type '{defn.name}'",
                        variant.location,
                        ErrorCode.TYPE_DUPLICATE_DEFINITION,
                    )
                variant_names.add(variant.name)

    def _collect_type_alias(self, alias: TypeAlias) -> None:
        """Collect a type alias."""
        self.type_aliases[alias.name] = (alias.type_params, alias.target_type)

    def _build_type_def_info(self, defn: TypeDef) -> TypeDefInfo:
        """Build resolved type information for a type definition."""
        variants: dict[str, list[tuple[str, Type]]] = {}
        variant_json_names: dict[str, str] = {}
        field_json_names: dict[tuple[str, str], str] = {}
        field_defaults: dict[tuple[str, str], Expression] = {}

        for variant in defn.variants:
            fields: list[tuple[str, Type]] = []
            seen_fields: set[str] = set()
            if variant.json_name is not None:
                variant_json_names[variant.name] = variant.json_name
            for field_name, field_type_annot in variant.fields:
                if field_name in seen_fields:
                    self._error(
                        f"Duplicate field name '{field_name}' in constructor "
                        f"'{variant.name}'",
                        variant.location,
                        ErrorCode.TYPE_DUPLICATE_DEFINITION,
                    )
                seen_fields.add(field_name)
                field_type = self._resolve_type(field_type_annot, defn.type_params)
                fields.append((field_name, field_type))
                if field_name in variant.field_json_names:
                    field_json_names[(variant.name, field_name)] = (
                        variant.field_json_names[field_name]
                    )
                if field_name in variant.field_defaults:
                    field_defaults[(variant.name, field_name)] = variant.field_defaults[
                        field_name
                    ]
            variants[variant.name] = fields
            variant._field_types = tuple(field_type for _, field_type in fields)

        info = TypeDefInfo(
            name=defn.name,
            type_params=defn.type_params,
            variants=variants,
            json_constructor_scope=defn._json_constructor_scope,
            json_rename_all=defn.json_rename_all,
            json_unknown=defn.json_unknown or "ignore",
            variant_json_names=variant_json_names,
            field_json_names=field_json_names,
            field_defaults=field_defaults,
        )
        mapping_error = validate_type_json_mapping(info)
        if mapping_error is not None:
            self._error(
                f"Invalid @json mapping on type '{defn.name}': {mapping_error}",
                defn.location,
                ErrorCode.TYPE_JSON_FORM,
            )
        return info

    def _check_type_def_defaults(
        self, program: Program, *, validate_effects: bool
    ) -> None:
        """Typecheck default field expressions on type definitions."""
        prev_async = self._in_async_function
        prev_main = self._in_main_function
        prev_ret = self.current_return_type
        self._in_async_function = False
        self._in_main_function = False
        self.current_return_type = None
        try:
            for defn in program.definitions:
                if not isinstance(defn, TypeDef):
                    continue
                type_info = self.type_defs.get(defn.name)
                if type_info is None:
                    continue
                rigid_subs: dict[str, Type] = {
                    tp: TypeParam(tp) for tp in defn.type_params
                }
                for variant in defn.variants:
                    if not variant.field_defaults:
                        continue
                    field_types = dict(type_info.variants.get(variant.name, ()))
                    for field_name, default_expr in variant.field_defaults.items():
                        field_type = field_types.get(field_name)
                        if field_type is None:
                            continue
                        expected_field_type = (
                            self._substitute_type_vars(field_type, rigid_subs)
                            if rigid_subs
                            else field_type
                        )
                        if not validate_effects:
                            actual = self._check_as(
                                default_expr, expected_field_type, self.global_env
                            )
                            if not self._types_strictly_compatible(
                                expected_field_type, actual
                            ):
                                self._error(
                                    f"Default value for field '{field_name}' of "
                                    f"{variant.name} has type {actual}, expected "
                                    f"{field_type}",
                                    default_expr.location,
                                )
                            self._record_expected_runtime_type(default_expr, field_type)
                        else:
                            effects = self._infer_expr_effects(
                                default_expr, self.global_env
                            )
                            if effects:
                                self._error(
                                    f"Default value for field '{field_name}' of "
                                    f"{variant.name} must be pure "
                                    f"(performs effects: {', '.join(sorted(effects))})",
                                    default_expr.location,
                                    ErrorCode.EFFECT_VIOLATION,
                                )
            if not validate_effects:
                self._check_cyclic_field_defaults(program)
        finally:
            self._in_async_function = prev_async
            self._in_main_function = prev_main
            self.current_return_type = prev_ret

    def _check_cyclic_field_defaults(self, program: Program) -> None:
        """Reject cyclic constructor field defaults (e.g. ``A(a: A = A())``)."""
        edges: dict[tuple[str, str], set[tuple[str, str]]] = {}
        locations: dict[tuple[str, str], SourceLocation] = {}
        for defn in program.definitions:
            if not isinstance(defn, TypeDef):
                continue
            for variant in defn.variants:
                for field_name, default_expr in variant.field_defaults.items():
                    key = (variant.name, field_name)
                    locations[key] = default_expr.location
                    deps: set[tuple[str, str]] = set()
                    stack: list[object] = [default_expr]
                    while stack:
                        node = stack.pop()
                        if isinstance(node, (list, tuple)):
                            stack.extend(node)
                        elif isinstance(node, ConstructorCall):
                            callee = self._constructors.get(node.constructor)
                            if callee is not None and node.argument_order:
                                callee_fields = callee.owner.variants[callee.name]
                                for (cf_name, _), idx in zip(
                                    callee_fields, node.argument_order
                                ):
                                    if idx == -1:
                                        deps.add((node.constructor, cf_name))
                            stack.extend(node.arguments)
                        elif dataclasses.is_dataclass(node) and not isinstance(
                            node, type
                        ):
                            stack.extend(
                                getattr(node, item.name)
                                for item in dataclasses.fields(node)
                                if not item.name.startswith("_")
                                and item.name != "location"
                            )
                    edges[key] = deps

        visited: set[tuple[str, str]] = set()
        visiting: set[tuple[str, str]] = set()

        def dfs(node: tuple[str, str]) -> bool:
            if node in visiting:
                return True
            if node in visited:
                return False
            visiting.add(node)
            for nxt in edges.get(node, ()):
                if dfs(nxt):
                    return True
            visiting.remove(node)
            visited.add(node)
            return False

        for key in edges:
            visiting.clear()
            if dfs(key):
                ctor, fname = key
                self._error(
                    f"Default value for field '{fname}' of {ctor} depends cyclically on itself",
                    locations[key],
                )

    def _refresh_type_def_variance(self, type_defs: dict[str, TypeDefInfo]) -> None:
        """Recompute variance until nested user-type relationships stabilize."""
        if not type_defs:
            return

        # An import and a local definition can share a bare name, so types are
        # looked up by their defining scope. Only a type without one goes by name.
        lookup = {**self.type_defs, **self._scoped_type_defs, **type_defs}
        lookup.update(
            (info.json_constructor_scope, info)
            for info in type_defs.values()
            if info.json_constructor_scope
        )

        # Record the actual lookups, including nested arguments and aliases.
        # Following the computation's short circuits avoids a second walk of
        # potentially shared type trees. Keep old edges if a later evaluation
        # short circuits earlier: a redundant revisit is harmless.
        readers: dict[str, set[int]] = {}

        # Re-exported types can carry previously computed values. Preserve
        # the original pass and declaration order even when a value shrinks:
        # a later reader can still run this pass, an earlier one must wait.
        names = list(type_defs)
        pending: list[tuple[int, int]] = []
        queued: set[int] = set()

        def refresh(pass_no: int, index: int) -> None:
            def read(type_: UserType) -> TypeDefInfo | None:
                key = type_.definition_scope or type_.name
                readers.setdefault(key, set()).add(index)
                return lookup.get(key)

            name = names[index]
            info = type_defs[name]
            invariant = self._compute_invariant_params(
                info.type_params, info.variants, read
            )
            if invariant == info.invariant_params:
                return
            info.invariant_params = invariant
            for reader in readers.get(info.json_constructor_scope or name, ()):
                if reader not in queued:
                    queued.add(reader)
                    due = pass_no if reader > index else pass_no + 1
                    heapq.heappush(pending, (due, reader))

        # The first pass is linear. Only previously visited declarations
        # can be readers, so the heap is needed solely for revisits.
        for index in range(len(names)):
            refresh(0, index)
        while pending:
            pass_no, index = heapq.heappop(pending)
            queued.remove(index)
            refresh(pass_no, index)

    @staticmethod
    def _compute_invariant_params(
        type_params: list[str],
        variants: dict[str, list[tuple[str, Type]]],
        lookup: Callable[[UserType], TypeDefInfo | None],
    ) -> frozenset[int]:
        """Determine which type parameters require invariant checking.

        A parameter is invariant if it is stored directly in an assignable
        user-type field, appears inside a mutable container (Array, Vec, Set,
        MutableMap), or occurs in a contravariant function-parameter position.
        """
        invariant: set[int] = set()
        for i, param in enumerate(type_params):
            for fields in variants.values():
                for _fname, ftype in fields:
                    if (
                        isinstance(ftype, TypeVar) and ftype.name == param
                    ) or TypeChecker._in_noncovariant_position(ftype, param, lookup):
                        invariant.add(i)
                        break
                else:
                    continue
                break
        return frozenset(invariant)

    @staticmethod
    def _in_noncovariant_position(
        t: Type, param: str, lookup: Callable[[UserType], TypeDefInfo | None]
    ) -> bool:
        """Return True if TypeVar *param* appears in an invariant or contravariant position."""
        if isinstance(t, TypeVar):
            return False
        if isinstance(t, (ArrayType, VecType, SetType)):
            return TypeChecker._occurs_in(param, t.element_type)
        if isinstance(t, MutableMapType):
            return TypeChecker._occurs_in(param, t.key_type) or TypeChecker._occurs_in(
                param, t.value_type
            )
        if isinstance(t, FuncType):
            if any(TypeChecker._occurs_in(param, p) for p in t.param_types):
                return True
            return TypeChecker._in_noncovariant_position(t.return_type, param, lookup)
        if isinstance(t, ListType):
            return TypeChecker._in_noncovariant_position(t.element_type, param, lookup)
        if isinstance(t, OptionType):
            return TypeChecker._in_noncovariant_position(t.value_type, param, lookup)
        if isinstance(t, ResultType):
            return TypeChecker._in_noncovariant_position(
                t.ok_type, param, lookup
            ) or TypeChecker._in_noncovariant_position(t.err_type, param, lookup)
        if isinstance(t, TupleType):
            return any(
                TypeChecker._in_noncovariant_position(e, param, lookup)
                for e in t.element_types
            )
        if isinstance(t, MapType):
            return TypeChecker._in_noncovariant_position(
                t.key_type, param, lookup
            ) or TypeChecker._in_noncovariant_position(t.value_type, param, lookup)
        if isinstance(t, AsyncType):
            return TypeChecker._in_noncovariant_position(t.result_type, param, lookup)
        if isinstance(t, UserType):
            type_info = lookup(t)
            if type_info is None:
                return any(TypeChecker._occurs_in(param, a) for a in t.type_args)
            return any(
                TypeChecker._occurs_in(param, arg)
                if i in type_info.invariant_params
                else TypeChecker._in_noncovariant_position(arg, param, lookup)
                for i, arg in enumerate(t.type_args)
            )
        return False

    def _collect_type_def(self, defn: TypeDef) -> None:
        """Collect a type definition."""
        info = self._build_type_def_info(defn)
        self._hide_constructors(info)
        self._register_type_def_info(info, defn.location)

    def _hide_constructors(self, info: TypeDefInfo) -> None:
        """Drop the constructors that the program's own type *info* hides.

        It replaces an earlier type of its name, with the constructors that
        came with it. Its own constructors also win over one imported under
        another name, and over one of an imported type of its name.
        """
        replaced = self.type_defs.get(info.name)
        for name in {*info.variants, *(replaced.variants if replaced else ())}:
            bound = self._constructors.get(name)
            if bound is None:
                continue
            if name in info.variants:
                hidden = bound.name != name or bound.owner.name == info.name
            else:
                hidden = bound.with_type and bound.owner is replaced
            if hidden:
                del self._constructors[name]

    def _register_type_def_info(
        self, info: TypeDefInfo, location: SourceLocation
    ) -> None:
        """Register local or imported types with the same constructor checks."""
        self.type_defs[info.name] = info
        self._scoped_type_defs[info.json_constructor_scope] = info
        for constructor_name in info.variants:
            self._bind_constructor(
                constructor_name, _ConstructorBinding(info, constructor_name), location
            )

    def _with_settled_effects(self, defn: FunctionDef, func_type: FuncType) -> FuncType:
        """*func_type* with the effects inferred for *defn*, if it declares none.

        A function without a `with` clause has the effects its body infers
        (spec 3.5), and a caller in another module must be charged them as a
        caller in the same module is. Only a checked module has settled
        effects; before that the signature is left as declared.
        """
        if defn.effects or not self.effects_settled:
            return func_type
        settled = self.global_env.lookup(defn.name)
        if not isinstance(settled, FuncType) or settled.effects == func_type.effects:
            return func_type
        return dataclasses.replace(func_type, effects=settled.effects)

    def _function_signature_from_def(
        self, defn: FunctionDef
    ) -> tuple[FuncType, list[str], int]:
        """Build a function signature and named-arg metadata."""
        type_params = defn.type_params or None
        param_types = tuple(
            self._resolve_type(p.param_type, type_params) for p in defn.params
        )
        return_type = self._resolve_type(defn.return_type, type_params)
        defn.__dict__["_resolved_return_type"] = return_type
        for param_type in param_types:
            self._validate_keyed_collection_type(param_type, defn.location)
        self._validate_keyed_collection_type(return_type, defn.location)

        if defn.is_async:
            return_type = AsyncType(return_type)

        effects = frozenset(defn.effects) if defn.effects else frozenset()
        func_type = FuncType(param_types, return_type, effects)
        if defn.is_extern:
            # Carried by the signature itself, so a use through an import, a
            # module namespace or an alias of the function finds it.
            func_type = dataclasses.replace(
                func_type, unavailable=self._extern_unavailable_message(defn)
            )
        param_names = [p.name for p in defn.params]
        num_defaults = sum(1 for p in defn.params if p.default_value is not None)
        return func_type, param_names, num_defaults

    def _check_implicit_extern_call(self, defn: FunctionDef) -> None:
        unavailable = self._extern_unavailable_message(defn)
        if unavailable is not None:
            self._error(unavailable, defn.location)

    def _extern_unavailable_message(self, defn: FunctionDef) -> str | None:
        """Why the target being checked cannot call extern *defn*, or None.

        Without a target there is nothing to reject: a call on a backend with
        no binding panics when it runs (proposal 0025).
        """
        profile = self._target_profile
        if profile is None or defn.extern_bindings is None:
            return None
        if "ffi" not in profile.capabilities:
            # Browser builds and the hosted runtime never grant `ffi`, so a
            # call there could only be denied.
            return (
                f"Extern function '{defn.name}' is not available on the "
                f"'{profile.target}' target: it never grants the 'ffi' capability"
            )
        needed = "python" if profile.runtime == "python" else "js"
        if needed not in defn.extern_bindings:
            return (
                f"Extern function '{defn.name}' is not available on the "
                f"'{profile.target}' target: it has no {needed} binding"
            )
        return None

    def _qualified_module_function_type_from_def(self, defn: FunctionDef) -> FuncType:
        """Build the qualified-call type used for module namespace access."""
        return self._function_signature_from_def(defn)[0]

    def _register_function_signature(
        self,
        name: str,
        func_type: FuncType,
        param_names: list[str],
        num_defaults: int,
        *,
        generic: GenericSignature | None = None,
    ) -> None:
        """Register a function signature into the global environment."""
        self.global_env.bind(name, func_type)
        self._user_defined_names.add(name)
        self._ambiguous_reexports.pop(name, None)
        self.func_param_names[name] = list(param_names)
        if num_defaults > 0:
            self.func_default_counts[name] = num_defaults
        else:
            self.func_default_counts.pop(name, None)
        if generic is not None:
            self._generic_functions[name] = generic
        else:
            self._generic_functions.pop(name, None)

    @staticmethod
    def _generic_signature(
        defn: FunctionDef, module: str | None
    ) -> GenericSignature | None:
        """Describe *defn* for its callers, or ``None`` if it is not generic."""
        if not defn.type_params:
            return None
        return GenericSignature(
            module=module,
            name=defn.name,
            type_params=tuple(defn.type_params),
            bounds=tuple(
                tuple(defn.type_param_bounds.get(param, ()))
                for param in defn.type_params
            ),
        )

    def _collect_function_sig(self, defn: FunctionDef) -> None:
        """Collect a function signature into the environment."""
        func_type, param_names, num_defaults = self._function_signature_from_def(defn)
        self._register_function_signature(
            defn.name,
            func_type,
            param_names,
            num_defaults,
            generic=self._generic_signature(defn, None),
        )

    def _collect_trait_def(self, defn: TraitDef) -> None:
        """Collect a trait definition."""
        if defn.name in self.trait_defs:
            self._error(
                f"Duplicate trait definition: '{defn.name}'",
                defn.location,
                ErrorCode.TYPE_DUPLICATE_DEFINITION,
            )
            return
        self.trait_defs[defn.name] = defn

        with self._allow_trait_self_type():
            for method_sig in defn.methods:
                param_types = [
                    self._resolve_type(param.param_type) for param in method_sig.params
                ]
                self._resolve_type(method_sig.return_type)
                # A call dispatches on its first argument, so a method whose
                # first parameter no `impl` type fits could never be called.
                if not param_types or not isinstance(
                    param_types[0], (UserType, AnyType)
                ):
                    self._error(
                        f"Trait method '{method_sig.name}' has no receiver: a call "
                        "picks the implementation by its first argument, so write "
                        f"'self' first, as in func {method_sig.name}(self"
                        f"{', ...' if method_sig.params else ''})",
                        method_sig.location,
                    )
                elif method_sig.params[0].default_value is not None:
                    self._error(
                        f"Parameter '{method_sig.params[0].name}' of trait method "
                        f"'{method_sig.name}' cannot have a default value: a call "
                        "picks the implementation by it",
                        method_sig.params[0].location,
                    )

        # Register each method name for trait dispatch lookup
        for method_sig in defn.methods:
            if method_sig.name not in self.trait_methods:
                self.trait_methods[method_sig.name] = []
            self.trait_methods[method_sig.name].append((defn.name, defn))

    def _trait_method_params(
        self, trait_name: str, method_name: str
    ) -> Sequence[Parameter]:
        """The parameters that the trait declares for its method."""
        trait_def = self.trait_defs.get(trait_name)
        for method_sig in trait_def.methods if trait_def is not None else ():
            if method_sig.name == method_name:
                return method_sig.params
        return ()

    @staticmethod
    def _substitute_trait_self(t: Type, replacement: Type) -> Type:
        """Replace `Self` in a trait signature with the concrete impl type."""
        if isinstance(t, UserType) and t.name == "Self" and not t.type_args:
            return replacement
        return map_type(
            t, lambda child: TypeChecker._substitute_trait_self(child, replacement)
        )

    def _reject_self_of_generic_type(
        self, defn: ImplDef, trait_def: TraitDef, self_type: UserType
    ) -> bool:
        """Report an impl for a generic type whose trait uses ``Self``.

        ``Self`` would be ``Stack``, which is no type without its arguments, so
        no way to write the method's types could be right.
        """
        type_params = ", ".join(self.type_defs[defn.target_type].type_params)
        if not type_params:
            return False
        for sig in trait_def.methods:
            with self._allow_trait_self_type():
                types = [self._resolve_type(param.param_type) for param in sig.params]
                types.append(self._resolve_type(sig.return_type))
            if any(self._substitute_trait_self(t, self_type) != t for t in types):
                # Not the method's own name: a type that does implement the
                # trait makes that name the trait's.
                prefix = rename_wire_name(defn.target_type, "snake_case")
                self._error(
                    f"Trait '{defn.trait_name}' cannot be implemented for "
                    f"'{defn.target_type}', a generic type: method '{sig.name}' uses "
                    f"Self, and an impl cannot say which {defn.target_type}"
                    f"[{type_params}] that is. Write a generic function instead, as in "
                    f"func {prefix}_{sig.name}[{type_params}]"
                    f"(self: {defn.target_type}[{type_params}])",
                    defn._target_location or defn.location,
                )
                return True
        return False

    def _check_impl_def(self, defn: ImplDef) -> None:
        """Verify and register an impl block."""
        # Verify trait exists
        if defn.trait_name not in self.trait_defs:
            self._lost_names.update(method.name for method in defn.methods)
            self._lost_impls.add(defn.target_type)
            if not self._is_lost(defn.trait_name):
                hint = _suggest_name(defn.trait_name, self.trait_defs)
                self._error(
                    f"Unknown trait: '{defn.trait_name}'{'.' if hint else ''}{hint}",
                    defn.location,
                )
            return

        # Verify target type exists
        if defn.target_type not in self.type_defs:
            self._lost_names.update(method.name for method in defn.methods)
            self._lost_impls.add(defn.trait_name)
            if self._is_lost(defn.target_type):
                return
            builtin = defn.target_type in (
                _BUILTIN_SIMPLE_TYPES.keys() | _PARAMETERIZED_BUILTIN_ARITY.keys()
            )
            if builtin or defn.target_type in self.type_aliases:
                self._error(
                    f"Cannot implement '{defn.trait_name}' for '{defn.target_type}', "
                    f"{'a built-in type' if builtin else 'a type alias'}: an impl "
                    "needs a type declared with constructors, such as "
                    "'type Name = Name(value: Int)'",
                    defn._target_location or defn.location,
                    ErrorCode.TYPE_UNDEFINED_TYPE,
                )
                return
            missing, fixes = self._missing_import_hint(
                defn.target_type, constructor=False
            )
            location = defn._target_location or defn.location
            if not missing:
                missing, fixes = _rename_fixes(
                    defn.target_type, self.type_defs, defn._target_location
                )
            self._error(
                f"Unknown type: '{defn.target_type}'{'.' if missing else ''}{missing}",
                location,
                ErrorCode.TYPE_UNDEFINED_TYPE,
                fixes,
            )
            return

        # Check for duplicate impl (before signature validation to avoid noisy errors)
        if (defn.trait_name, defn.target_type) in self.impl_registry:
            self._error(
                f"Duplicate implementation of trait '{defn.trait_name}' "
                f"for type '{defn.target_type}'",
                defn.location,
                ErrorCode.TYPE_DUPLICATE_DEFINITION,
            )
            return

        trait_def = self.trait_defs[defn.trait_name]
        impl_self_type = UserType(
            defn.target_type,
            definition_scope=self.type_defs[defn.target_type].json_constructor_scope,
        )

        if self._reject_self_of_generic_type(defn, trait_def, impl_self_type):
            # Its methods' types cannot be right: check what uses them only.
            self._rejected_impls.add(id(defn))
            self.impl_registry[(defn.trait_name, defn.target_type)] = {
                method.name: FuncType((_ANY_TYPE,) * len(method.params), _ANY_TYPE)
                for method in defn.methods
            }
            self._register_trait_dispatchers(trait_def)
            return
        self._validate_impl_method_names(defn)

        renamed = self._reject_undeclared_methods(defn, trait_def)

        # Build a map of implemented method names to their FunctionDef nodes;
        # a repeated method was reported above, so keep the first.
        impl_method_map: dict[str, FunctionDef] = {}
        for method in defn.methods:
            impl_method_map.setdefault(method.name, method)

        # Verify all required methods are implemented and signatures match
        for sig in trait_def.methods:
            if sig.name not in impl_method_map:
                if sig.name in renamed:
                    continue  # reported where the impl has the other name
                self._error(
                    f"Missing implementation of method '{sig.name}' "
                    f"for trait '{defn.trait_name}' on type '{defn.target_type}'",
                    defn.location,
                )
                continue

            impl_method = impl_method_map[sig.name]

            # Verify parameter count matches
            if len(impl_method.params) != len(sig.params):
                self._error(
                    f"Method '{sig.name}' in impl '{defn.trait_name}' for "
                    f"'{defn.target_type}' has {len(impl_method.params)} parameters, "
                    f"expected {len(sig.params)}",
                    impl_method.location,
                )
                continue

            self._inherit_defaults(defn, sig, impl_method)

            # Verify return type matches
            with self._allow_trait_self_type():
                expected_ret = self._resolve_type(sig.return_type)
            expected_ret = self._substitute_trait_self(expected_ret, impl_self_type)
            actual_ret = self._resolve_type(impl_method.return_type)
            if not self._types_strictly_compatible(expected_ret, actual_ret):
                self._error(
                    f"Method '{sig.name}' return type mismatch: "
                    f"{_mismatch(expected_ret, actual_ret)}",
                    impl_method.location,
                )

            # Verify parameter types match (skip 'self' name check, check types)
            for i, (sig_param, impl_param) in enumerate(
                zip(sig.params, impl_method.params)
            ):
                with self._allow_trait_self_type():
                    sig_type = self._resolve_type(sig_param.param_type)
                expected_type = self._substitute_trait_self(sig_type, impl_self_type)
                if (
                    i == 0
                    and isinstance(expected_type, UserType)
                    and (expected_type.name, expected_type.definition_scope)
                    != (impl_self_type.name, impl_self_type.definition_scope)
                ):
                    # Reported here, not on the trait: the type named first can
                    # still implement it.
                    self._error(
                        f"Trait '{defn.trait_name}' cannot be implemented for "
                        f"'{defn.target_type}': method '{sig.name}' takes "
                        f"{expected_type} first, and a call picks the "
                        "implementation by its first argument",
                        impl_param.location,
                    )
                    continue
                impl_type = self._resolve_type(impl_param.param_type)
                # The impl must take every value the trait promises to take, and
                # a dispatched call converts none of them, so an Int parameter
                # cannot stand for a Float one, nor the reverse.
                if not (
                    self._types_strictly_compatible(expected_type, impl_type)
                    and self._types_strictly_compatible(impl_type, expected_type)
                ):
                    self._error(
                        f"Method '{sig.name}' parameter {i + 1} type mismatch: "
                        f"{_mismatch(expected_type, impl_type)}",
                        impl_param.location,
                    )

        # Register the implementation
        method_types: dict[str, FuncType] = {}
        for method in defn.methods:
            if method.name in method_types:
                continue
            param_types = tuple(self._resolve_type(p.param_type) for p in method.params)
            return_type = self._resolve_type(method.return_type)
            method.__dict__["_resolved_return_type"] = return_type
            effects = frozenset(method.effects) if method.effects else frozenset()
            method_types[method.name] = FuncType(param_types, return_type, effects)

        self.impl_registry[(defn.trait_name, defn.target_type)] = method_types
        target_info = self.type_defs[defn.target_type]
        defn._target_constructors = tuple(target_info.variants)
        defn._target_scope = target_info.json_constructor_scope

        self._register_trait_dispatchers(trait_def)

    def _register_trait_dispatchers(self, trait_def: TraitDef) -> None:
        """Bind each method's dispatch function, which `describe(c)` calls."""
        for sig in trait_def.methods:
            with self._allow_trait_self_type():
                sig_param_types = tuple(
                    self._resolve_type(p.param_type) for p in sig.params
                )
                sig_return_type = self._resolve_type(sig.return_type)
            # Only bind if not already bound (first impl registers the dispatch name)
            if sig.name not in self._user_defined_names:
                dispatch_type = FuncType(sig_param_types, sig_return_type)
                self.global_env.bind(sig.name, dispatch_type)
                self._user_defined_names.add(sig.name)
                self.func_param_names[sig.name] = [p.name for p in sig.params]
                self.func_default_counts[sig.name] = sum(
                    p.default_value is not None for p in sig.params
                )

    def _check_test_block(self, test_block: TestBlock) -> None:
        """Type check a test block's body."""
        self._unit_body, self._undeclared = test_block.body, {}
        env = self.global_env.child()
        for stmt in test_block.body:
            self._check_statement(stmt, env)

    def _collect_tested_names(self, stmts) -> None:
        """Walk statements to find function names called in test blocks."""
        for node in stmts:
            for child in vars(node).values():
                if isinstance(child, list):
                    for item in child:
                        if hasattr(item, "__dict__"):
                            self._collect_tested_names([item])
                elif hasattr(child, "__dict__"):
                    self._collect_tested_names([child])
            if isinstance(node, FunctionCall):
                if isinstance(node.function, Identifier):
                    self._tested_by_block.add(node.function.name)

    @contextmanager
    def _generic_body_scope(self, defn: FunctionDef) -> Iterator[None]:
        """Resolve *defn*'s type parameters as rigid types while checking it."""
        previous = self._rigid_type_params
        self._rigid_type_params = {
            param: close_bounds(defn.type_param_bounds.get(param, ()))
            for param in defn.type_params
        }
        try:
            yield
        finally:
            self._rigid_type_params = previous

    def _validate_function_type_params(
        self, defn: FunctionDef, *, is_impl_method: bool = False
    ) -> None:
        """Check the type parameter list of a generic function definition."""
        if not defn.type_params:
            return
        if is_impl_method:
            self._error(
                f"Impl method '{defn.name}' cannot declare type parameters; "
                "move the generic code into a top-level function and call it "
                "from the method",
                defn.location,
                ErrorCode.TYPE_GENERIC_PARAMS,
            )
            return
        if defn.name in _NON_GENERIC_ENTRYPOINTS:
            self._error(
                f"Function '{defn.name}' is an entrypoint and cannot declare "
                "type parameters",
                defn.location,
                ErrorCode.TYPE_GENERIC_PARAMS,
            )
            return
        known_types = (
            set(_BUILTIN_SIMPLE_TYPES)
            | set(_PARAMETERIZED_BUILTIN_ARITY)
            | set(_RESERVED_TYPE_NAMES)
            | set(self.type_aliases)
            | set(self.type_defs)
        )
        for declared in self._declared_user_types:
            known_types.update(declared)
        used = set()
        for param in defn.params:
            used |= self._type_annotation_names(param.param_type)
        used |= self._type_annotation_names(defn.return_type)
        for param_name, bounds in defn.type_param_bounds.items():
            for bound in bounds:
                if bound in BUILTIN_BOUNDS or bound in self.trait_defs:
                    continue
                if self._is_lost(bound):
                    continue
                hint = _suggest_name(bound, [*BUILTIN_BOUNDS, *self.trait_defs])
                self._error(
                    f"Unknown bound '{bound}' on type parameter {param_name} of "
                    f"'{defn.name}': a bound is Num, Ord, Hash or the name of a "
                    f"trait{'.' if hint else ''}{hint}",
                    defn.location,
                    ErrorCode.TYPE_UNKNOWN_BOUND,
                )
        seen: set[str] = set()
        for name in defn.type_params:
            if name in seen:
                self._error(
                    f"Duplicate type parameter '{name}' in function '{defn.name}'",
                    defn.location,
                    ErrorCode.TYPE_GENERIC_PARAMS,
                )
                continue
            seen.add(name)
            if name in known_types:
                taken = known_types.union(defn.type_params)
                free = next((p for p in "TUVWXYZ" if p not in taken), f"{name}Param")
                self._error(
                    f"Type parameter '{name}' of function '{defn.name}' has the "
                    f"same name as the type '{name}'; choose another name, "
                    f"such as '{free}'",
                    defn.location,
                    ErrorCode.TYPE_GENERIC_PARAMS,
                )
            elif name not in used:
                self._error(
                    f"Type parameter '{name}' of function '{defn.name}' is not "
                    "used in any parameter type or the return type, so a call "
                    "could never determine it; remove it",
                    defn.location,
                    ErrorCode.TYPE_GENERIC_PARAMS,
                )

    def _check_parameter_defaults(self, params: Sequence[Parameter]) -> None:
        """Type check the default values of *params*."""
        for param in params:
            if param.default_value is not None:
                expected_type = self._resolve_type(param.param_type)
                default_type = self._check_as(
                    param.default_value, expected_type, self.global_env
                )
                self._record_expected_runtime_type(param.default_value, expected_type)
                if not self._types_strictly_compatible(expected_type, default_type):
                    self._error(
                        f"Default value type mismatch for '{param.name}': "
                        f"{_mismatch(expected_type, default_type)}"
                        + self._lambda_effect_cause(
                            expected_type,
                            default_type,
                            param.default_value,
                            self.global_env,
                        ),
                        param.default_value.location,
                    )

    def _check_function_def(
        self,
        defn: FunctionDef,
        *,
        update_signature: bool = True,
        validate_effects: bool = True,
        is_impl_method: bool = False,
    ) -> None:
        """Type check a function definition."""
        self._validate_function_type_params(defn, is_impl_method=is_impl_method)
        with self._generic_body_scope(defn):
            self._check_function_def_in_scope(
                defn,
                update_signature=update_signature,
                validate_effects=validate_effects,
            )

    def _check_function_def_in_scope(
        self,
        defn: FunctionDef,
        *,
        update_signature: bool,
        validate_effects: bool,
    ) -> None:
        """Type check a function definition with its type parameters in scope."""
        if defn.is_extern:
            self._check_extern_def(defn)
            return
        # Enforce example requirement - every function must have at least one example
        # Exception: 'main' and app lifecycle functions don't require examples
        # In app mode, all functions are exempt (game helpers can't easily have examples)
        # Functions called from test blocks are also exempt
        _EXEMPT_FROM_EXAMPLES = {"main", "init", "update", "render"}
        tested_by_block: set = getattr(self, "_tested_by_block", set())
        requires_example = self._example_policy == "all" or (
            self._example_policy == "exported" and defn.exported
        )
        if (
            requires_example
            and not defn.specs.examples
            and defn.name not in _EXEMPT_FROM_EXAMPLES
            and not self._is_app_mode
            and not defn.is_async
            and defn.untested_reason is None
            and not defn.no_example
            and defn.name not in tested_by_block
        ):
            inputs = ", ".join(param.name for param in defn.params) or "()"
            self._error(
                f"Function '{defn.name}' must have at least one example clause, as "
                f"in 'example {inputs} -> result'. Where it can have none, such as "
                "for reading a file, write @untested(\"reason\") before 'func'",
                defn.location,
            )

        # Validate effect annotations
        for effect_name in defn.effects:
            if effect_name not in VALID_EFFECTS:
                self._error(
                    f"Unknown effect '{effect_name}'. "
                    f"Valid effects are: {', '.join(sorted(VALID_EFFECTS))}",
                    defn.location,
                    ErrorCode.EFFECT_UNKNOWN,
                )

        # Validate no duplicate parameter names
        seen_params = set()
        for param in defn.params:
            if param.name in seen_params:
                self._error(
                    f"Duplicate parameter name '{param.name}'",
                    param.location,
                    ErrorCode.TYPE_DUPLICATE_DEFINITION,
                )
            seen_params.add(param.name)

        self._validate_ensures_result_binding_collisions(defn)

        self._unit_body, self._undeclared = defn.body, {}

        # Create local environment with parameters
        local_env = self.global_env.child()

        for param in defn.params:
            param_type = self._resolve_type(param.param_type)
            param._resolved_type = param_type
            local_env.bind(param.name, param_type)
            self._record_binding(param.name, param_type, param.location, local_env)

        self._check_parameter_defaults(defn.params)

        # Set current return type for return statement checking
        # For async functions, the actual return type (not wrapped in AsyncType)
        self.current_return_type = self._resolve_type(defn.return_type)

        # Track async and main context
        prev_async = self._in_async_function
        self._in_async_function = defn.is_async
        prev_main = self._in_main_function
        self._in_main_function = defn.name == "main"

        # Check specification clauses
        self._check_specs(defn, local_env)

        # A return type the source left out (a parse error, reported with
        # the fix that writes this one) is inferred as a block lambda's is.
        inferring_return = isinstance(defn.return_type, InferredType)
        if inferring_return:
            self._lambda_return_types = []

        # Check body
        self._statement_types.clear()
        for stmt in defn.body:
            self._check_statement(stmt, local_env)
        self._record_unit_ownership(defn)

        if inferring_return:
            assert isinstance(defn.return_type, InferredType)
            defn.return_type._inferred = self._inferred_function_return_type(
                [type_ for _, type_ in self._lambda_return_types or []]
            )
            self._lambda_return_types = None
        # Check return-path coverage for non-Unit functions
        elif not isinstance(self.current_return_type, UnitType):
            if not self._definitely_returns(defn.body):
                self._report_missing_return(defn)

        if validate_effects:
            inferred = self._infer_function_effects(
                defn, self._effect_env_for_function(defn)
            )
            declared = frozenset(defn.effects) if defn.effects else None

            if declared is not None:
                # Check for invalid declared effects (already validated above)
                # Check that body doesn't exceed declared effects
                undeclared = inferred - declared
                if undeclared:
                    added = ", ".join(sorted(undeclared))
                    fixes: tuple[Fix, ...] = ()
                    if defn._effects_end is not None:
                        fixes = (
                            insert_fix(
                                f"Declare {added}", [(defn._effects_end, f", {added}")]
                            ),
                        )
                    self._error(
                        f"Function '{defn.name}' performs undeclared effects: "
                        f"{added}. "
                        f"Declared effects: {', '.join(sorted(declared)) if declared else '(pure)'}"
                        f"{self._explain_undeclared_effects(defn, undeclared)}",
                        defn.location,
                        ErrorCode.EFFECT_VIOLATION,
                        fixes,
                    )
                # Use declared effects as the function's signature effects
                final_effects = declared
            else:
                # No explicit annotation — use inferred effects
                final_effects = inferred

            # Update the function's type in the environment with inferred/declared effects
            if update_signature:
                existing_type = self.global_env.lookup(defn.name)
                if (
                    isinstance(existing_type, FuncType)
                    and existing_type.effects != final_effects
                ):
                    updated = FuncType(
                        existing_type.param_types,
                        existing_type.return_type,
                        final_effects,
                    )
                    self.global_env.bind(defn.name, updated)

        self.current_return_type = None
        self._in_async_function = prev_async
        self._in_main_function = prev_main

    def _check_extern_def(self, defn: FunctionDef) -> None:
        """Check an extern function's signature (proposal 0025).

        An extern has no body, examples or contracts: the parser rejects
        them. What is left is its types, each of which must cross the host
        boundary, and the shapes and user-type descriptors the runtimes
        convert with.
        """
        codec_defs = {**self.type_defs, **self._scoped_type_defs}
        builder = ExternShapeBuilder(codec_defs)
        seen: set[str] = set()
        param_shapes = []
        for param in defn.params:
            if param.name in seen:
                self._error(
                    f"Duplicate parameter name '{param.name}'",
                    param.location,
                    ErrorCode.TYPE_DUPLICATE_DEFINITION,
                )
            seen.add(param.name)
            param_type = self._resolve_type(param.param_type)
            param._resolved_type = param_type
            try:
                param_shapes.append(builder.param_shape(param_type))
            except ExternTypeError as exc:
                self._error(
                    f"Extern function '{defn.name}' cannot take parameter "
                    f"'{param.name}': {exc}",
                    param.location,
                    ErrorCode.TYPE_EXTERN_TYPE,
                )
        return_type = self._resolve_type(defn.return_type)
        try:
            return_shape = builder.return_shape(return_type)
        except ExternTypeError as exc:
            self._error(
                f"Extern function '{defn.name}' cannot return {return_type}: {exc}",
                defn.return_type.location,
                ErrorCode.TYPE_EXTERN_TYPE,
            )
            return
        if len(param_shapes) == len(defn.params):
            defn._extern_shapes = ExternCodec(
                tuple(param_shapes), return_shape, dict(builder.types)
            )

    def _inferred_function_return_type(self, return_types: list[Type]) -> Type | None:
        """The one type a function's ``return`` values agree on, if any.

        A value whose type is unknown (a recursive call's, while the
        function's own return type is being inferred) adds nothing.
        """
        known = [
            return_type
            for return_type in return_types
            if not isinstance(return_type, NeverType)
            and not self._contains_any(return_type)
        ]
        if not return_types:
            return UnitType()
        if not known:
            return None
        result = known[0]
        for return_type in known[1:]:
            merged = self._merged_type(result, return_type)
            if merged is None:
                return None
            result = merged
        if self._has_type_vars(result) and not self._rigid_type_params:
            return None
        return result

    def _validate_ensures_result_binding_collisions(self, defn: FunctionDef) -> None:
        """Reject user bindings that collide with `ensures result`."""
        if not defn.specs.ensures:
            return

        for param in defn.params:
            if param.name == "result":
                self._error_result_binding_collision("parameter", param.location)

        for stmt in defn.body:
            self._validate_no_result_binding_in_statement(stmt)

    def _error_result_binding_collision(
        self, binding_kind: str, location: SourceLocation
    ) -> None:
        self._error(
            "`result` is reserved in functions with ensures clauses; "
            f"rename this {binding_kind} so `ensures result` unambiguously "
            "refers to the return value",
            location,
        )

    def _validate_no_result_binding_in_statement(self, stmt: Statement) -> None:
        if isinstance(stmt, (LetStatement, VarStatement)):
            if stmt.name == "result":
                self._error_result_binding_collision("binding", stmt.location)
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, TupleDestructureStatement):
            if "result" in stmt.names:
                self._error_result_binding_collision(
                    "destructured binding", stmt.location
                )
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, PatternDestructureStatement):
            if "result" in pattern_bound_names(stmt.pattern):
                self._error_result_binding_collision(
                    "destructured binding", stmt.location
                )
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, AssignStatement):
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, IndexAssignStatement):
            self._validate_no_result_binding_in_expr(stmt.target)
            self._validate_no_result_binding_in_expr(stmt.index)
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, FieldAssignStatement):
            self._validate_no_result_binding_in_expr(stmt.target)
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, IfStatement):
            chain = else_if_chain(stmt)
            for link in chain:
                self._validate_no_result_binding_in_expr(link.condition)
                self._validate_no_result_binding_in_statements(link.then_body)
            self._validate_no_result_binding_in_statements(chain[-1].else_body)
        elif isinstance(stmt, WhileStatement):
            self._validate_no_result_binding_in_expr(stmt.condition)
            self._validate_no_result_binding_in_statements(stmt.body)
        elif isinstance(stmt, ForStatement):
            if stmt.variable == "result":
                self._error_result_binding_collision("loop variable", stmt.location)
            self._validate_no_result_binding_in_expr(stmt.iterable)
            self._validate_no_result_binding_in_statements(stmt.body)
        elif isinstance(stmt, MatchStatement):
            self._validate_no_result_binding_in_expr(stmt.scrutinee)
            self._validate_no_result_binding_in_match_arms(stmt.arms)
        elif isinstance(stmt, ReturnStatement):
            self._validate_no_result_binding_in_expr(stmt.value)
        elif isinstance(stmt, (ExpressionStatement, AssertStatement)):
            self._validate_no_result_binding_in_expr(stmt.expression)

    def _validate_no_result_binding_in_statements(self, stmts: list[Statement]) -> None:
        for stmt in stmts:
            self._validate_no_result_binding_in_statement(stmt)

    def _validate_no_result_binding_in_match_arms(self, arms: list[MatchArm]) -> None:
        for arm in arms:
            self._validate_no_result_binding_in_pattern(arm.pattern)
            if arm.guard is not None:
                self._validate_no_result_binding_in_expr(arm.guard)
            self._validate_no_result_binding_in_statements(arm.body)

    def _validate_no_result_binding_in_pattern(self, pattern: Pattern) -> None:
        if isinstance(pattern, VariablePattern):
            if pattern.name == "result":
                self._error_result_binding_collision(
                    "pattern binding", pattern.location
                )
        elif isinstance(pattern, RestPattern):
            if pattern.name == "result":
                self._error_result_binding_collision(
                    "rest pattern binding", pattern.location
                )
        elif isinstance(pattern, ConstructorPattern):
            for subpattern in pattern.subpatterns:
                self._validate_no_result_binding_in_pattern(subpattern)
        elif isinstance(pattern, (ListPattern, TuplePattern)):
            for element in pattern.elements:
                self._validate_no_result_binding_in_pattern(element)

    def _validate_no_result_binding_in_expr(self, expr: Expression | None) -> None:
        if expr is None:
            return
        if isinstance(expr, FStringExpr):
            for part in expr.parts:
                if not isinstance(part, str):
                    self._validate_no_result_binding_in_expr(part)
        elif isinstance(expr, ListLiteral):
            for element in expr.elements:
                self._validate_no_result_binding_in_expr(element)
        elif isinstance(expr, MapLiteral):
            for entry in expr.entries:
                self._validate_no_result_binding_in_expr(entry.key)
                self._validate_no_result_binding_in_expr(entry.value)
        elif isinstance(expr, ListComprehension):
            if expr.variable == "result":
                self._error_result_binding_collision(
                    "list comprehension variable", expr.location
                )
            self._validate_no_result_binding_in_expr(expr.iterable)
            self._validate_no_result_binding_in_expr(expr.condition)
            self._validate_no_result_binding_in_expr(expr.element_expr)
        elif isinstance(expr, AwaitExpr):
            self._validate_no_result_binding_in_expr(expr.expr)
        elif isinstance(expr, BinaryOp):
            self._validate_no_result_binding_in_expr(expr.left)
            self._validate_no_result_binding_in_expr(expr.right)
        elif isinstance(expr, UnaryOp):
            self._validate_no_result_binding_in_expr(expr.operand)
        elif isinstance(expr, FunctionCall):
            self._validate_no_result_binding_in_expr(expr.function)
            for call_arg in expr.arguments:
                self._validate_no_result_binding_in_expr(call_arg.value)
        elif isinstance(expr, IndexAccess):
            self._validate_no_result_binding_in_expr(expr.target)
            self._validate_no_result_binding_in_expr(expr.index)
        elif isinstance(expr, FieldAccess):
            self._validate_no_result_binding_in_expr(expr.target)
        elif isinstance(expr, Pipeline):
            self._validate_no_result_binding_in_expr(expr.initial)
            for stage in expr.stages:
                self._validate_no_result_binding_in_expr(stage.function)
                for stage_arg in stage.arguments:
                    self._validate_no_result_binding_in_expr(stage_arg)
        elif isinstance(expr, LambdaExpr):
            for param in expr.params:
                if param.name == "result":
                    self._error_result_binding_collision(
                        "lambda parameter", param.location
                    )
            self._validate_no_result_binding_in_expr(expr.body)
            if expr.block_body is not None:
                self._validate_no_result_binding_in_statements(expr.block_body)
        elif isinstance(expr, MatchExpr):
            self._validate_no_result_binding_in_expr(expr.scrutinee)
            self._validate_no_result_binding_in_match_arms(expr.arms)
        elif isinstance(expr, ConstructorCall):
            for ctor_arg in expr.arguments:
                self._validate_no_result_binding_in_expr(ctor_arg)
        elif isinstance(expr, TupleExpr):
            for element in expr.elements:
                self._validate_no_result_binding_in_expr(element)
        elif isinstance(expr, TypedHole):
            self._validate_no_result_binding_in_expr(expr.constraint)
        elif isinstance(expr, PropagateExpr):
            self._validate_no_result_binding_in_expr(expr.operand)
        elif isinstance(expr, WithExpr):
            self._validate_no_result_binding_in_expr(expr.target)
            for _field_name, value in expr.updates:
                self._validate_no_result_binding_in_expr(value)

    def _effect_env_for_function(self, defn: FunctionDef) -> TypeEnv:
        """Build the local environment used for effect inference."""
        local_env = self.global_env.child()
        for param in defn.params:
            param_type = self._resolve_type(param.param_type)
            local_env.bind(param.name, param_type)
        return local_env

    def _stable_effects_for_function(self, defn: FunctionDef) -> frozenset[str]:
        """Return the final effect set for a function definition."""
        with self._generic_body_scope(defn):
            local_env = self._effect_env_for_function(defn)
            inferred = self._infer_function_effects(defn, local_env)
        if defn.effects:
            return frozenset(defn.effects)
        return inferred

    def _stabilize_function_effects(self, program: Program) -> None:
        """Iteratively infer effects for functions until signatures stabilize."""
        functions: list[FunctionDef] = []
        impl_methods: list[tuple[ImplDef, FunctionDef]] = []

        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                functions.append(defn)
            elif isinstance(defn, ImplDef):
                for method in defn.methods:
                    impl_methods.append((defn, method))

        # When inference only rechecks identifiers, the only varying inputs
        # are the effects on those names. Record even shadowed names (an
        # unnecessary revisit is harmless). Trait dispatch has a separate
        # registry, and tools can observe repeated binding records. Keep
        # full passes for both, and if any recheck needs more than a name.
        selective = not impl_methods and self.binding_types is None
        readers: dict[str, list[int]] = {}
        first_pass = True
        pending: Iterable[int] = range(len(functions))
        while True:
            changed: set[str] = set()

            for index in pending:
                defn = functions[index]
                existing_type = self.global_env.lookup(defn.name)
                if not isinstance(existing_type, FuncType):
                    continue
                if selective and first_pass:
                    self._effect_reads = set()
                    try:
                        final_effects = self._stable_effects_for_function(defn)
                        if self._effect_reads is None or self.errors:
                            selective = False
                        else:
                            for name in self._effect_reads:
                                readers.setdefault(name, []).append(index)
                    finally:
                        self._effect_reads = None
                else:
                    final_effects = self._stable_effects_for_function(defn)
                if existing_type.effects != final_effects:
                    self.global_env.bind(
                        defn.name,
                        FuncType(
                            existing_type.param_types,
                            existing_type.return_type,
                            final_effects,
                        ),
                    )
                    changed.add(defn.name)

            for impl_def, method in impl_methods:
                method_types = self.impl_registry.get(
                    (impl_def.trait_name, impl_def.target_type)
                )
                if method_types is None or method.name not in method_types:
                    continue
                existing_type = method_types[method.name]
                final_effects = self._stable_effects_for_function(method)
                if existing_type.effects != final_effects:
                    method_types[method.name] = FuncType(
                        existing_type.param_types,
                        existing_type.return_type,
                        final_effects,
                    )
                    changed.add(method.name)

            if not changed:
                break
            first_pass = False
            if selective:
                pending = sorted({i for name in changed for i in readers.get(name, ())})

    def _infer_body_effects(
        self, stmts: list[Statement], env: TypeEnv
    ) -> frozenset[str]:
        """Infer effects from a list of statements."""
        effects: set[str] = set()
        for stmt in stmts:
            effects |= self._infer_stmt_effects(stmt, env)
        return frozenset(effects)

    def _infer_function_effects(
        self, defn: FunctionDef, env: TypeEnv
    ) -> frozenset[str]:
        """Infer effects from defaults, specs, and the function body.

        Defaults run in the declaration's global scope. Include their effects
        conservatively in the signature, even at calls supplying every argument.
        """
        # Effect inference may revisit an unannotated initializer to learn its
        # type. That visit needs this function's context even during the global
        # signature-stabilization pass, where no function is otherwise active.
        with (
            self._function_context(
                self._resolve_type(defn.return_type),
                is_async=defn.is_async,
                is_main=defn.name == "main",
            ),
            self._effect_inference(),
        ):
            # Proposal 0019: writes into collections the body owns are masked.
            self._owned_names = self._checked_unit_ownership(defn)
            effects: set[str] = set(self._infer_specs_effects(defn, env))
            for param in defn.params:
                if param.default_value is not None:
                    effects |= self._infer_expr_effects(
                        param.default_value, self.global_env
                    )
            effects |= self._infer_body_effects(defn.body, env)
            return frozenset(effects)

    @contextmanager
    def _effect_inference(self) -> Iterator[None]:
        """Mark expression re-checks as effect inference's own (proposal 0019).

        Effect inference re-checks initializers, callees and scrutinees in an
        approximate environment of its own. Those re-checks must not replace
        the ownership and write facts the real check recorded.
        """
        self._effect_inference_depth += 1
        try:
            yield
        finally:
            self._effect_inference_depth -= 1

    @contextmanager
    def _effect_origins_paused(self) -> Iterator[None]:
        """Record no origins while a lambda's own type is computed.

        Typing a lambda infers its body's effects, but those reach the
        enclosing unit only where the lambda is called, so its body's sites
        are origins only through that call.
        """
        saved = self._effect_origins
        self._effect_origins = None
        try:
            yield
        finally:
            self._effect_origins = saved

    def _note_effect_origin(
        self,
        effects: Iterable[str],
        location: SourceLocation | None,
        describe: Callable[[], str],
        inner: Mapping[str, str] | None = None,
    ) -> None:
        """While an E310 is explained, record a site that charges *effects*.

        *inner* gives, per effect, the cause inside the local closure the
        site calls.
        """
        origins = self._effect_origins
        if origins is None or location is None:
            return
        description: str | None = None
        for effect in effects:
            if description is None:
                description = describe()
            site = _EffectSite(location, description, (inner or {}).get(effect, ""))
            origins.setdefault(effect, []).append(site)

    def _explain_undeclared_effects(
        self, defn: FunctionDef, undeclared: Iterable[str]
    ) -> str:
        """Name the first site in *defn* that charges each undeclared effect.

        Re-runs *defn*'s effect inference with origin recording on, which
        only happens for a function that is already being rejected. Returns
        the text to append to the E310 message, or "" when no site is known.
        """
        saved_lambdas = self._local_lambdas
        saved_scopes = self._local_lambda_scopes
        self._local_lambdas = _let_bound_lambdas(defn)
        self._local_lambda_scopes = {}
        self._effect_origins = {}
        errors_before = len(self.errors)
        try:
            self._infer_function_effects(defn, self._effect_env_for_function(defn))
            origins = self._effect_origins
        finally:
            # The explanation only decorates the E310; whatever its re-check
            # reports is already reported, or an artifact of re-checking.
            del self.errors[errors_before:]
            self._effect_origins = None
            self._local_lambdas = saved_lambdas
            self._local_lambda_scopes = saved_scopes
        causes = [
            f"'{effect}' from {cause}"
            for effect, cause in _first_effect_causes(origins, undeclared)
        ]
        if not causes:
            return ""
        return ". First use: " + "; ".join(causes)

    def _local_lambda_causes(
        self, lam: LambdaExpr, env: TypeEnv, effects: Iterable[str]
    ) -> dict[str, str]:
        """The first site in *lam*'s body that charges each of *effects*.

        Runs the lambda's own effect inference, with its own owned names
        (rule L5 of proposal 0019), with origin recording on.
        """
        saved_origins = self._effect_origins
        saved_owned = self._owned_names
        self._effect_origins = {}
        self._owned_names = self._checked_unit_ownership(lam)
        errors_before = len(self.errors)
        try:
            with self._effect_inference():
                self._callback_expr_effects(lam, env)
            origins = self._effect_origins
        finally:
            del self.errors[errors_before:]
            self._effect_origins = saved_origins
            self._owned_names = saved_owned
        return dict(_first_effect_causes(origins, effects))

    def _lambda_effect_cause(
        self, expected: Type, actual: Type, value: Expression | None, env: TypeEnv
    ) -> str:
        """Why a lambda carries effects the function type it must match lacks.

        For an E300 where *value*, a lambda, has type *actual* and the context
        expects *expected*: the first site in the lambda's body that charges
        each extra effect, as text to append, or "". A generic function used
        as a value carries those of the methods it calls. *value* is None where
        the value was not written as an expression, as for a pipeline stage
        that receives the previous stage's result.
        """
        if isinstance(value, PlaceholderExpr):
            value = value._piped_value
        if (
            value is None
            or not isinstance(expected, FuncType)
            or not isinstance(actual, FuncType)
        ):
            return ""
        extra = actual.effects - expected.effects
        if not extra:
            return ""
        if isinstance(value, LambdaExpr):
            causes = self._local_lambda_causes(value, env, extra)
        else:
            bound = self._bound_effects(value)
            causes = {effect: bound[effect] for effect in extra & bound.keys()}
        if not causes:
            return ""
        carrier = "lambda" if isinstance(value, LambdaExpr) else "function"
        return f". The {carrier} carries " + "; ".join(
            f"'{effect}' from {causes[effect]}" for effect in sorted(causes)
        )

    def _note_call_origin(
        self, call: FunctionCall, effects: frozenset[str], env: TypeEnv
    ) -> None:
        """Record *call* as charging *effects*, through a local closure's body."""
        if not effects:
            return
        lam = self._called_local_lambda(call, env)
        scope = None if lam is None else self._local_lambda_scopes.get(id(lam))
        inner = self._bound_effects(call.function)
        if lam is not None and scope is not None:
            self._lambdas_being_explained.add(id(lam))
            try:
                inner = self._local_lambda_causes(lam, scope, effects)
            finally:
                self._lambdas_being_explained.discard(id(lam))
        self._note_effect_origin(
            effects, call.location, lambda: self._describe_call(call), inner
        )

    def _called_local_lambda(
        self, call: FunctionCall, env: TypeEnv
    ) -> LambdaExpr | None:
        """The `let`-bound lambda *call* calls, when that is certain enough.

        The name must be bound locally, by a `let` written before the call,
        and the lambda must not already be explained further out (a lambda
        whose body calls an outer function of its own name).
        """
        callee = call.function
        if call._method_call or not isinstance(callee, Identifier):
            return None
        lam = self._local_lambdas.get(callee.name)
        if (
            lam is None
            or id(lam) in self._lambdas_being_explained
            or env.binding_scope(callee.name) in (None, self.global_env)
        ):
            return None
        written_before = (lam.location.line, lam.location.column) < (
            call.location.line,
            call.location.column,
        )
        return lam if written_before else None

    def _describe_call(self, call: FunctionCall) -> str:
        """Name what *call* calls, as written, for an effect origin."""
        written = self._describe_written_collection(call, mutated_argument(call))
        if call._method_call:
            return f"calling method '{call._method_call}'{written}"
        callee = call.function
        if isinstance(callee, Identifier):
            return f"calling '{callee.name}'{written}"
        if isinstance(callee, FieldAccess) and isinstance(
            callee.target, (Identifier, TypeIdentifier)
        ):
            # A module-qualified call: `Util.shout(...)`.
            return f"calling '{callee.target.name}.{callee.field_name}'"
        return "calling a function value"

    def _describe_written_collection(
        self, write: FunctionCall | PipelineStage, collection: Expression | None
    ) -> str:
        """`` on 'v'``, for a mutating builtin's write into the name ``v``."""
        if not isinstance(collection, Identifier):
            return ""
        entry = self._write_classifications.get(id(write))
        captured = (
            entry is not None and entry[0] is write and entry[1].locality == "captured"
        )
        return f" on {'captured variable ' if captured else ''}'{collection.name}'"

    def _describe_write(
        self, stmt: AssignStatement | FieldAssignStatement | IndexAssignStatement
    ) -> str:
        """Say what a charged write writes, for an effect origin."""
        entry = self._write_classifications.get(id(stmt))
        captured = (
            entry is not None and entry[0] is stmt and entry[1].locality == "captured"
        )
        if isinstance(stmt, AssignStatement):
            kind = "captured variable" if captured else "variable"
            return f"assigning {kind} '{stmt.target}'"
        chain = _write_containers(stmt.target)
        root = cast(Identifier, chain[0]).name if chain else None
        if isinstance(stmt, FieldAssignStatement):
            what = f"field '{stmt.field_name}'"
        else:
            what = "an element"
        if root is None:
            return f"writing {what}"
        owner = f"captured variable '{root}'" if captured else f"'{root}'"
        return f"writing {what} of {owner}"

    def _record_unit_ownership(self, unit: FunctionDef | LambdaExpr) -> frozenset[str]:
        """Compute the names *unit* owns, after its statements were checked.

        Ownership reads which calls the check resolved to allocating builtins,
        so only a real check records it; under effect inference the last real
        check's answer is returned instead.
        """
        if self._effect_inference_depth:
            return self._checked_unit_ownership(unit)
        owned: frozenset[str] = (
            function_owned_names(unit)
            if isinstance(unit, FunctionDef)
            else lambda_owned_names(unit)
        )
        self._unit_owned_names[id(unit)] = (unit, owned)
        return owned

    def _checked_unit_ownership(self, unit: FunctionDef | LambdaExpr) -> frozenset[str]:
        """The names *unit* owns, as its last real check computed; none if unchecked."""
        entry = self._unit_owned_names.get(id(unit))
        if entry is None or entry[0] is not unit:
            return frozenset()
        return entry[1]

    def _set_write_classification(
        self,
        write: Statement | FunctionCall | PipelineStage,
        classification: _WriteClassification | None,
    ) -> None:
        """Record (or, with None, forget) what a write's check found."""
        if self._effect_inference_depth:
            return
        if classification is None:
            self._write_classifications.pop(id(write), None)
        else:
            self._write_classifications[id(write)] = (write, classification)

    def _classify_builtin_write(
        self,
        write: FunctionCall | PipelineStage,
        collection: Expression | None,
        env: TypeEnv,
    ) -> None:
        """Classify a mutating builtin's write into its *collection* argument.

        Only a name can be owned. A path (``grid[0]``, ``box.items``) ends in a
        collection some other storage holds, and anything else is unknown, so
        both stay charged. A collection allocated in the argument itself is
        gone after the call.
        """
        if isinstance(collection, Identifier):
            classification = _WriteClassification(
                root=collection.name,
                locality=self._binding_locality(collection.name, env),
                root_is_reference=True,
            )
        elif collection is not None and is_fresh_expression(collection):
            classification = _WriteClassification(root=None, locality="unit-local")
        else:
            classification = _WriteClassification(root=None, locality="unresolved")
        self._set_write_classification(write, classification)

    def _charged_call_effects(
        self,
        write: FunctionCall | PipelineStage,
        collection: Expression | None,
        effects: frozenset[str],
    ) -> frozenset[str]:
        """*effects* without the ``mutation`` of a builtin write nobody can see.

        *collection* is what a mutating builtin writes, None for other callees.
        """
        if (
            collection is None
            or "mutation" not in effects
            or self._write_is_observable(write)
        ):
            return effects
        return effects - {"mutation"}

    def _write_is_observable(
        self,
        write: AssignStatement
        | FieldAssignStatement
        | IndexAssignStatement
        | FunctionCall
        | PipelineStage,
    ) -> bool:
        """Do masking rules L2 and L3 of proposal 0019 leave this write charged?

        Reads only the classification the write's check recorded. A write
        with none (its check stopped at an error, or never ran) is charged, and
        so is one whose root is captured or does not resolve.
        """
        entry = self._write_classifications.get(id(write))
        if entry is None or entry[0] is not write:
            return True
        classification = entry[1]
        if classification.locality != "unit-local":
            return True
        if isinstance(write, AssignStatement):
            return False  # L2: the unit's own cell.
        if not classification.later_hops_are_values:
            return True  # L3: the write reaches a reference below the root.
        return (
            classification.root_is_reference
            and classification.root not in self._owned_names
        )

    def _binding_locality(self, name: str, env: TypeEnv) -> _WriteLocality:
        """Where *name* is bound, relative to the unit being checked.

        Unknown never masks: a name with no binding is unresolved, and a
        module-scope binding (or one outside the checker's scopes) is
        captured. Inside a lambda, a binding at or above its capture
        environment is captured, by the walk ``_record_captured_binding`` uses.
        """
        binding_scope = env.binding_scope(name)
        if binding_scope is None:
            return "unresolved"
        if binding_scope is self.global_env:
            return "captured"
        scope: TypeEnv | None = binding_scope.parent
        while scope is not None and scope is not self.global_env:
            scope = scope.parent
        if scope is None or self._capture_path(binding_scope) is not None:
            return "captured"
        return "unit-local"

    def _classify_container_write(
        self, target: Expression, env: TypeEnv
    ) -> _WriteClassification:
        """Classify an index or field write into *target*, just after its check.

        Container types come from each prefix's ``_resolved_type``, which
        checking *target* set; a missing one counts as a reference.
        """
        chain = _write_containers(target)
        if chain is None:
            return _WriteClassification(root=None, locality="unresolved")
        root = cast(Identifier, chain[0])
        return _WriteClassification(
            root=root.name,
            locality=self._binding_locality(root.name, env),
            root_is_reference=not isinstance(
                root._resolved_type, _VALUE_CONTAINER_TYPES
            ),
            later_hops_are_values=all(
                isinstance(node._resolved_type, _VALUE_CONTAINER_TYPES)
                for node in chain[1:]
            ),
        )

    def _infer_specs_effects(self, defn: FunctionDef, env: TypeEnv) -> frozenset[str]:
        """Infer effects from requires and ensures clauses."""
        effects: set[str] = set()
        for req in defn.specs.requires:
            effects |= self._infer_expr_effects(req.condition, env)

        ensures_env = env.child()
        ensures_env.bind("result", self._resolve_type(defn.return_type))
        for ens in defn.specs.ensures:
            effects |= self._infer_expr_effects(ens.condition, ensures_env)
        return frozenset(effects)

    def _infer_stmt_effects(self, stmt: Statement, env: TypeEnv) -> set[str]:
        """Infer effects from a single statement."""
        check_front_end_deadline()
        effects: set[str] = set()

        if isinstance(stmt, ExpressionStatement):
            effects |= self._infer_expr_effects(stmt.expression, env)
        elif isinstance(stmt, LetStatement):
            if (
                self._effect_origins is not None
                and self._local_lambdas.get(stmt.name) is stmt.value
            ):
                # Its body is explained, at a later call, in the scope it
                # captures from, not the caller's (which may shadow a name).
                self._local_lambda_scopes[id(stmt.value)] = env
            effects |= self._infer_expr_effects(stmt.value, env)
            binding_type = (
                self._resolve_type(stmt.type_annotation)
                if stmt.type_annotation is not None
                else self._check_expression(stmt.value, env)
            )
            env.bind(stmt.name, binding_type)
        elif isinstance(
            stmt,
            (AssignStatement, FieldAssignStatement, IndexAssignStatement),
        ):
            # Proposal 0019, L2 and L3: only a write a caller (or a later call
            # of the same closure) can observe is a mutation.
            if self._write_is_observable(stmt):
                effects.add("mutation")
                if self._effect_origins is not None:
                    self._note_effect_origin(
                        ("mutation",),
                        stmt.location,
                        lambda: self._describe_write(stmt),
                    )
            if isinstance(stmt, (FieldAssignStatement, IndexAssignStatement)):
                effects |= self._infer_expr_effects(stmt.target, env)
            if isinstance(stmt, IndexAssignStatement):
                effects |= self._infer_expr_effects(stmt.index, env)
            effects |= self._infer_expr_effects(stmt.value, env)
        elif isinstance(stmt, VarStatement):
            # L1: declaring a var is never an effect.
            effects |= self._infer_expr_effects(stmt.value, env)
            binding_type = (
                self._resolve_type(stmt.type_annotation)
                if stmt.type_annotation is not None
                else self._check_expression(stmt.value, env)
            )
            env.bind(stmt.name, binding_type, mutable=True)
        elif isinstance(stmt, ReturnStatement):
            if stmt.value is not None:
                effects |= self._infer_expr_effects(stmt.value, env)
        elif isinstance(stmt, IfStatement):
            chain = else_if_chain(stmt)
            for link in chain:
                effects |= self._infer_expr_effects(link.condition, env)
                effects |= self._infer_body_effects(link.then_body, env.child())
            effects |= self._infer_body_effects(chain[-1].else_body, env.child())
        elif isinstance(stmt, WhileStatement):
            effects |= self._infer_expr_effects(stmt.condition, env)
            effects |= self._infer_body_effects(stmt.body, env.child())
        elif isinstance(stmt, ForStatement):
            effects |= self._infer_expr_effects(stmt.iterable, env)
            body_env = env.child()
            body_env.bind(stmt.variable, self._resolve_type(stmt.var_type))
            effects |= self._infer_body_effects(stmt.body, body_env)
        elif isinstance(stmt, MatchStatement):
            effects |= self._infer_expr_effects(stmt.scrutinee, env)
            scrutinee_type = self._check_expression(stmt.scrutinee, env)
            for arm in stmt.arms:
                arm_env = env.child()
                self._bind_pattern_effect_env(arm.pattern, scrutinee_type, arm_env)
                if arm.guard is not None:
                    effects |= self._infer_expr_effects(arm.guard, arm_env)
                effects |= self._infer_body_effects(arm.body, arm_env)
        elif isinstance(stmt, AssertStatement):
            effects |= self._infer_expr_effects(stmt.expression, env)
        elif isinstance(stmt, TupleDestructureStatement):
            # L1: a mutable destructure only declares vars.
            effects |= self._infer_expr_effects(stmt.value, env)
            tuple_type = self._resolve_type(stmt.type_annotation)
            if isinstance(tuple_type, TupleType):
                for name, element_type in zip(stmt.names, tuple_type.element_types):
                    env.bind(name, element_type, mutable=stmt.mutable)
        elif isinstance(stmt, PatternDestructureStatement):
            effects |= self._infer_expr_effects(stmt.value, env)
            target_type = self._resolve_type(stmt.type_annotation)
            self._bind_pattern_effect_env(
                stmt.pattern, target_type, env, mutable=stmt.mutable
            )

        return effects

    def _trait_dispatch_effects(
        self, expr: FunctionCall, env: TypeEnv
    ) -> frozenset[str]:
        """Use the same lexical dispatch and receiver ordering as call checking."""
        outer = self._known_receiver
        resolved = self._resolve_trait_call(expr, env)
        self._known_receiver = outer
        return resolved[0].effects if resolved is not None else frozenset()

    def _may_name_trait_method(self, callee: Identifier, env: TypeEnv) -> bool:
        """Whether *callee* names a trait's method unless a local hides it.

        The first impl binds the name. Until then it is bound nowhere, or to a
        builtin, and a call through a type parameter's bound still means it.
        """
        if callee.name not in self.trait_methods:
            return False
        scope = self._name_env(callee, env).binding_scope(callee.name)
        return scope is None or scope is self.global_env

    def _resolve_trait_call(
        self, expr: FunctionCall, env: TypeEnv
    ) -> tuple[FuncType, list[str], list[CallArg | None]] | None:
        """Resolve a trait implementation using normalized receiver arguments."""
        callee = expr.function
        if (
            not isinstance(callee, Identifier)
            or not self._may_name_trait_method(callee, env)
            or not expr.arguments
        ):
            return None

        for trait_name, _trait_def in self.trait_methods[callee.name]:
            param_names = [
                param.name
                for param in self._trait_method_params(trait_name, callee.name)
            ]
            ordered_args = self._try_reorder_call_args(expr.arguments, param_names)
            if not ordered_args or ordered_args[0] is None:
                continue
            receiver_type = self._check_receiver(ordered_args[0].value, env)
            method_type = self._trait_method_type(
                trait_name, callee.name, receiver_type
            )
            if method_type is None:
                continue
            self._bind_trait_callee(callee, trait_name, method_type, receiver_type, env)
            return method_type, param_names, ordered_args
        return None

    def _bind_trait_callee(
        self,
        callee: Identifier,
        trait_name: str,
        method_type: FuncType,
        receiver_type: Type,
        env: TypeEnv,
    ) -> None:
        """Record the trait whose method *callee* calls on *receiver_type*."""
        callee._trait = trait_name
        callee._trait_parameter = None
        if isinstance(receiver_type, TypeParam):
            callee._trait_parameter = receiver_type.name
            # Any impl may run, and one may return Int for the trait's Float.
            callee._trait_result_promotion = float_shape(method_type.return_type)
        if not callee._global_callee:
            self._record_captured_binding(callee.name, env)

    def _resolve_trait_stage(
        self, stage: PipelineStage, piped_type: Type, env: TypeEnv
    ) -> FuncType | None:
        """The type of the trait method a pipeline stage calls, if it does.

        As in a call, the first argument is the receiver: the piped value,
        unless the stage writes another argument first.
        """
        callee = stage.function
        if not isinstance(callee, Identifier) or not self._may_name_trait_method(
            callee, env
        ):
            return None
        receiver_type = piped_type
        if any(isinstance(arg, PlaceholderExpr) for arg in stage.arguments):
            first = stage.arguments[0]
            if not isinstance(first, PlaceholderExpr):
                receiver_type = self._check_expression(first, env)
        for trait_name, _trait_def in self.trait_methods[callee.name]:
            method_type = self._trait_method_type(
                trait_name, callee.name, receiver_type
            )
            if method_type is not None:
                self._bind_trait_callee(
                    callee, trait_name, method_type, receiver_type, env
                )
                callee._resolved_type = method_type
                return method_type
        return None

    def _trait_method_type(
        self, trait_name: str, method_name: str, receiver_type: Type
    ) -> FuncType | None:
        """The type of a trait's method on *receiver_type*, if it has one."""
        if isinstance(receiver_type, TypeParam):
            # `[T: Shape]` promises an impl at every instantiation; the
            # call dispatches on the value at run time, as for any ADT.
            if not receiver_type.has_bound(trait_name):
                return None
            return self._bounded_trait_method_type(
                trait_name, method_name, receiver_type
            )
        method_types = self._impl_for(trait_name, receiver_type)
        return None if method_types is None else method_types.get(method_name)

    def _impl_for(self, trait_name: str, type_: Type) -> dict[str, FuncType] | None:
        """The method types of the trait's impl for *type_*, if there is one.

        Another module's type of the same name is a different type.
        """
        if not isinstance(type_, UserType):
            return None
        info = self.type_defs.get(type_.name)
        if info is not None and info.json_constructor_scope != type_.definition_scope:
            return None
        return self.impl_registry.get((trait_name, type_.name))

    def _bounded_trait_method_type(
        self, trait_name: str, method_name: str, receiver: TypeParam
    ) -> FuncType | None:
        """A trait method's type when called through a type parameter bound.

        Trait signatures declare no effects, so the call carries the effects
        of every implementation this program can see.
        """
        trait_def = self.trait_defs.get(trait_name)
        if trait_def is None:
            return None
        method_sig = next((m for m in trait_def.methods if m.name == method_name), None)
        if method_sig is None:
            return None
        with self._allow_trait_self_type():
            param_types = tuple(
                self._substitute_trait_self(self._resolve_type(p.param_type), receiver)
                for p in method_sig.params
            )
            return_type = self._substitute_trait_self(
                self._resolve_type(method_sig.return_type), receiver
            )
        effects: frozenset[str] = frozenset()
        for (impl_trait, _type_name), methods in self.impl_registry.items():
            if impl_trait == trait_name and method_name in methods:
                effects |= methods[method_name].effects
        return FuncType(param_types, return_type, effects)

    def _callback_expr_effects(
        self,
        expr: Expression,
        env: TypeEnv,
        caller: FunctionCall | PipelineStage | None = None,
    ) -> set[str]:
        """Effects performed when an effect-polymorphic builtin calls *expr*."""
        if isinstance(expr, PlaceholderExpr) and expr._piped_value is not None:
            expr = expr._piped_value
        if isinstance(expr, LambdaExpr):
            lambda_env = env.child()
            for param in expr.params:
                param_type = getattr(param, "_resolved_type", None) or _ANY_TYPE
                lambda_env.bind(param.name, param_type)
            if expr.block_body is not None:
                return set(self._infer_body_effects(expr.block_body, lambda_env))
            if expr.body is not None:
                return self._infer_expr_effects(expr.body, lambda_env)
            return set()
        arg_type = self._check_expression(expr, env)
        if isinstance(arg_type, FuncType):
            self._note_effect_origin(
                arg_type.effects,
                expr.location,
                lambda: self._describe_callback(expr, caller),
                self._bound_effects(expr),
            )
            return set(arg_type.effects)
        return set()

    def _describe_callback(
        self, expr: Expression, caller: FunctionCall | PipelineStage | None
    ) -> str:
        """Say which function value a builtin calls back, for an effect origin."""
        passed = f"'{expr.name}'" if isinstance(expr, Identifier) else "a function"
        if isinstance(caller, FunctionCall):
            callee = self._describe_call(caller).removeprefix("calling ")
            return f"passing {passed} to {callee}"
        if isinstance(caller, PipelineStage):
            callee = self._describe_stage(caller).removeprefix("calling ")
            return f"passing {passed} to {callee}"
        return f"passing {passed}"

    def _describe_stage(
        self, stage: PipelineStage, piped: Expression | None = None
    ) -> str:
        """Name what a pipeline stage calls, for an effect origin."""
        if isinstance(stage.function, Identifier):
            written = self._describe_written_collection(
                stage, mutated_stage_argument(stage, piped)
            )
            return f"calling '{stage.function.name}'{written}"
        return "calling a pipeline stage"

    def _infer_expr_effects(self, expr: Expression, env: TypeEnv) -> set[str]:
        """Infer effects from an expression."""
        if type(expr) in _LEAF_EXPRS:
            return set()
        effects: set[str] = set()

        if isinstance(expr, FunctionCall):
            # Infer effects from arguments first
            for arg in expr.arguments:
                effects |= self._infer_expr_effects(arg.value, env)

            # Calling any expression invokes the effects carried by its
            # function type. This includes indexed/computed callees, not only
            # identifiers and inline lambdas.
            callee = expr.function
            effects |= self._infer_expr_effects(callee, env)
            callee_type: Type | None = None
            if (
                not isinstance(callee, Identifier)
                or callee.name in self._user_defined_names
                or (
                    callee._trait is None
                    and not (
                        self.errors
                        and self._name_env(callee, env).lookup(callee.name) is None
                    )
                )
            ):
                # The name of a trait method that no type implements yet is
                # unbound, or a builtin's. An undefined function is already
                # reported as one.
                callee_type = self._check_expression(callee, env)
            call_effects: frozenset[str] = frozenset()
            if isinstance(callee_type, FuncType):
                call_effects = callee_type.effects
                if callee_type.effect_polymorphic:
                    for arg in expr.arguments:
                        effects |= self._callback_expr_effects(arg.value, env, expr)

            if isinstance(callee, Identifier):
                call_effects |= self._trait_dispatch_effects(expr, env)
            elif isinstance(callee, FieldAccess):
                # Module-qualified call: mod.func(...)
                if isinstance(callee.target, Identifier):
                    mod_exports = self._module_exports.get(callee.target.name)
                    if mod_exports:
                        module_callee_type = mod_exports.get(callee.field_name)
                        if isinstance(module_callee_type, FuncType):
                            call_effects |= module_callee_type.effects
            call_effects = self._charged_call_effects(
                expr, mutated_argument(expr), call_effects
            )
            effects |= call_effects
            if self._effect_origins is not None:
                self._note_call_origin(expr, call_effects, env)
        elif isinstance(expr, BinaryOp):
            effects |= self._infer_expr_effects(expr.left, env)
            effects |= self._infer_expr_effects(expr.right, env)

        elif isinstance(expr, UnaryOp):
            effects |= self._infer_expr_effects(expr.operand, env)

        elif isinstance(expr, IfStatement):
            # If-expression
            effects |= self._infer_expr_effects(expr.condition, env)
            effects |= self._infer_body_effects(expr.then_body, env.child())
            if expr.else_body:
                effects |= self._infer_body_effects(expr.else_body, env.child())

        elif isinstance(expr, MatchExpr):
            effects |= self._infer_expr_effects(expr.scrutinee, env)
            scrutinee_type = self._check_expression(expr.scrutinee, env)
            for arm in expr.arms:
                arm_env = env.child()
                self._bind_pattern_effect_env(arm.pattern, scrutinee_type, arm_env)
                if arm.guard is not None:
                    effects |= self._infer_expr_effects(arm.guard, arm_env)
                effects |= self._infer_body_effects(arm.body, arm_env)

        elif isinstance(expr, Pipeline):
            effects |= self._infer_expr_effects(expr.initial, env)
            piped: Expression | None = expr.initial
            piped_type: Type | None = None  # what the stage before returns
            for stage in expr.stages:
                if stage._call is not None:
                    effects |= self._infer_expr_effects(stage._call, env)
                    piped, piped_type = None, stage._resolved_type
                    continue
                effects |= self._infer_expr_effects(stage.function, env)
                callee_type = stage._trait_method_type or self._check_expression(
                    stage.function, env
                )
                if isinstance(callee_type, FuncType):
                    stage_effects = self._charged_call_effects(
                        stage, mutated_stage_argument(stage, piped), callee_type.effects
                    )
                    effects |= stage_effects
                    self._note_effect_origin(
                        stage_effects,
                        stage.location,
                        partial(self._describe_stage, stage, piped),
                        self._bound_effects(stage.function),
                    )
                    if callee_type.effect_polymorphic:
                        if piped is not None:
                            effects |= self._callback_expr_effects(piped, env, stage)
                        elif isinstance(piped_type, FuncType):
                            effects |= piped_type.effects
                            self._note_effect_origin(
                                piped_type.effects,
                                stage.location,
                                partial(
                                    self._describe_callback,
                                    PlaceholderExpr(stage.location),
                                    stage,
                                ),
                            )
                        for stage_arg in stage.arguments:
                            effects |= self._callback_expr_effects(
                                stage_arg, env, stage
                            )
                for stage_arg in stage.arguments:
                    effects |= self._infer_expr_effects(stage_arg, env)
                piped, piped_type = None, stage._resolved_type

        elif isinstance(expr, ConstructorCall):
            for ctor_arg in expr.arguments:
                effects |= self._infer_expr_effects(ctor_arg, env)

        elif isinstance(expr, FieldAccess):
            effects |= self._infer_expr_effects(expr.target, env)

        elif isinstance(expr, IndexAccess):
            effects |= self._infer_expr_effects(expr.target, env)
            effects |= self._infer_expr_effects(expr.index, env)

        elif isinstance(expr, LambdaExpr):
            # Lambda effects are not propagated to the enclosing function —
            # they only matter when the lambda is actually called
            pass

        elif isinstance(expr, ListLiteral):
            for elem in expr.elements:
                effects |= self._infer_expr_effects(elem, env)

        elif isinstance(expr, MapLiteral):
            for entry in expr.entries:
                effects |= self._infer_expr_effects(entry.key, env)
                effects |= self._infer_expr_effects(entry.value, env)

        elif isinstance(expr, ListComprehension):
            effects |= self._infer_expr_effects(expr.iterable, env)
            comp_env = env.child()
            comp_env.bind(expr.variable, self._resolve_type(expr.var_type))
            effects |= self._infer_expr_effects(expr.element_expr, comp_env)
            if expr.condition:
                effects |= self._infer_expr_effects(expr.condition, comp_env)

        elif isinstance(expr, TupleExpr):
            for elem in expr.elements:
                effects |= self._infer_expr_effects(elem, env)

        elif isinstance(expr, FStringExpr):
            for part in expr.parts:
                if not isinstance(part, str):
                    effects |= self._infer_expr_effects(part, env)

        elif isinstance(expr, AwaitExpr):
            effects |= self._infer_expr_effects(expr.expr, env)

        elif isinstance(expr, PropagateExpr):
            effects |= self._infer_expr_effects(expr.operand, env)

        elif isinstance(expr, WithExpr):
            for _field_name, update_expr in expr.updates:
                effects |= self._infer_expr_effects(update_expr, env)
            effects |= self._infer_expr_effects(expr.target, env)

        return effects

    def _definitely_returns(self, stmts: list[Statement]) -> bool:
        """Check if a list of statements definitely returns on all paths."""
        return any(self._stmt_definitely_returns(stmt) for stmt in stmts)

    def _stmt_definitely_returns(self, stmt: Statement) -> bool:
        """Check if a single statement definitely returns."""
        if isinstance(stmt, ReturnStatement):
            return True

        if isinstance(stmt, ExpressionStatement) and stmt._diverges:
            return True

        if isinstance(stmt, IfStatement):
            # Every branch must definitely return
            chain = else_if_chain(stmt)
            return self._definitely_returns(chain[-1].else_body) and all(
                self._definitely_returns(link.then_body) for link in chain
            )

        if isinstance(stmt, MatchStatement):
            # All arms must definitely return
            if not stmt.arms:
                return False
            return all(self._definitely_returns(arm.body) for arm in stmt.arms)

        # While/for loops don't guarantee return (might not execute)
        # Let/var/assign statements don't return
        return False

    def _check_specs(self, defn: FunctionDef, env: TypeEnv) -> None:
        """Type check specification clauses (requires, ensures, examples)."""
        # Check requires clauses - must be Bool
        for req in defn.specs.requires:
            req_type = self._check_expression(req.condition, env)
            if not self._usable_as(req_type, BoolType):
                self._error(
                    f"Requires clause must be Bool, got {req_type}",
                    req.condition.location,
                )

        # Check ensures clauses - must be Bool, can use 'result' keyword
        ensures_env = env.child()
        ensures_env.bind("result", self.current_return_type)  # type: ignore[arg-type]
        for ens in defn.specs.ensures:
            ens_type = self._check_expression(ens.condition, ensures_env)
            if not self._usable_as(ens_type, BoolType):
                self._error(
                    f"Ensures clause must be Bool, got {ens_type}",
                    ens.condition.location,
                )

        # Check example clauses - input types must match params, output must match return
        # Each example of a generic function is a separate instantiation, as
        # a call is, so it sees the signature's type variables, not the
        # rigid parameters the body sees.
        type_params = defn.type_params or None
        param_types = [
            self._resolve_type(p.param_type, type_params) for p in defn.params
        ]
        return_type = (
            self._resolve_type(defn.return_type, type_params)
            if type_params
            else self.current_return_type
        )
        required_count = sum(1 for p in defn.params if p.default_value is None)
        total_count = len(defn.params)
        example_subs: dict[str, Type] | None = None

        def example_compatible(expected: Type, actual: Type) -> bool:
            if example_subs is None:
                return self._types_strictly_compatible(expected, actual)
            if self._has_type_vars(actual):
                # As for call arguments: rename rigid variables, keep inference
                # placeholders, so ``example Leaf -> 0`` binds ``Tree[T]``.
                actual = self._freshen_type_vars(
                    actual, "__example_", self._placeholder_identity_mapping(actual)
                )
            return self._types_compatible_with_subs(expected, actual, example_subs)

        def shown(expected: Type | None) -> Type | None:
            # Name the instantiated type in a diagnostic: "expected Int", not "T".
            if example_subs is None or expected is None:
                return expected
            return self._apply_substitutions(expected, example_subs)

        def lambda_cause(
            expected: Type | None, actual: Type, value: Expression | None
        ) -> str:
            # Against the type the message shows, as for a call argument.
            wanted = shown(expected)
            if wanted is None:
                return ""
            return self._lambda_effect_cause(wanted, actual, value, self.global_env)

        for ex in defn.specs.examples:
            example_subs = {} if type_params else None
            # Check input expression type
            if total_count > 1 and isinstance(ex.input_expr, TupleExpr):
                written = len(ex.input_expr.elements)
                ex.input_expr._context_type = TupleType(tuple(param_types[:written]))
            elif total_count:
                ex.input_expr._context_type = param_types[0]
            input_type = self._check_expression(ex.input_expr, self.global_env)

            if total_count == 0:
                if not (
                    isinstance(input_type, UnitType)
                    or (
                        isinstance(input_type, TupleType)
                        and len(input_type.element_types) == 0
                    )
                ):
                    self._error(
                        f"Example expects 0 inputs, got {input_type}",
                        ex.input_expr.location,
                        ErrorCode.TYPE_WRONG_ARITY,
                    )
            elif total_count == 1:
                if required_count == 0 and (
                    isinstance(input_type, UnitType)
                    or (
                        isinstance(input_type, TupleType)
                        and len(input_type.element_types) == 0
                    )
                ):
                    pass
                elif not example_compatible(param_types[0], input_type):
                    self._error(
                        f"Example input type mismatch: {_mismatch(shown(param_types[0]), input_type)}"
                        + lambda_cause(param_types[0], input_type, ex.input_expr),
                        ex.input_expr.location,
                    )
            elif total_count > 1:
                # The example may supply any arity between `required_count`
                # and `total_count`; omitted trailing parameters use defaults.
                if isinstance(input_type, TupleType):
                    arity = len(input_type.element_types)
                    if arity < required_count or arity > total_count:
                        self._error(
                            f"Example expects {required_count}..{total_count} "
                            f"inputs, got {arity}",
                            ex.input_expr.location,
                            ErrorCode.TYPE_WRONG_ARITY,
                        )
                    else:
                        for i, (expected, actual) in enumerate(
                            zip(param_types[:arity], input_type.element_types)
                        ):
                            if not example_compatible(expected, actual):
                                self._error(
                                    f"Example input {i + 1} type mismatch: {_mismatch(shown(expected), actual)}"
                                    + lambda_cause(
                                        expected,
                                        actual,
                                        ex.input_expr.elements[i]
                                        if isinstance(ex.input_expr, TupleExpr)
                                        else None,
                                    ),
                                    ex.input_expr.location,
                                )
                else:
                    # Scalar input: only valid when exactly one positional
                    # argument is expected (i.e., the first parameter is
                    # required and every other parameter has a default).
                    if required_count <= 1 <= total_count:
                        if not example_compatible(param_types[0], input_type):
                            self._error(
                                f"Example input type mismatch: {_mismatch(shown(param_types[0]), input_type)}"
                                + lambda_cause(
                                    param_types[0], input_type, ex.input_expr
                                ),
                                ex.input_expr.location,
                            )
                    else:
                        self._error(
                            f"Example input for a {total_count}-parameter "
                            f"function (with {required_count} required) must be "
                            f"a tuple, got {input_type}",
                            ex.input_expr.location,
                        )

            if total_count and not isinstance(input_type, UnitType):
                # An example's inputs are widened as a call's arguments are.
                wanted_input = param_types[0]
                if total_count > 1 and isinstance(input_type, TupleType):
                    arity = len(input_type.element_types)
                    wanted_input = TupleType(tuple(param_types[:arity]))
                self._record_expected_runtime_type(ex.input_expr, wanted_input)

            # Check output expression type. A panics example states no value:
            # only its inputs are checked, and a type parameter they leave
            # unbound stays a variable, which every bound accepts. An
            # expected value written as a panic is E330, reported before the
            # expression is checked, so `-> panics` is never offered E301's
            # "Did you mean 'panic'?" fix.
            if ex.output_expr is not None and not self._report_example_panic_form(ex):
                ex.output_expr._context_type = shown(return_type)
                output_type = self._check_expression(ex.output_expr, self.global_env)
                if not example_compatible(return_type, output_type):  # type: ignore[arg-type]
                    self._error(
                        f"Example output type mismatch: {_mismatch(shown(return_type), output_type)}"
                        + lambda_cause(return_type, output_type, ex.output_expr),
                        ex.output_expr.location,
                    )
            generic = self._generic_signature(defn, None)
            if generic is not None and example_subs is not None:
                instance = self._generic_instance(generic, example_subs)
                # A test-harness build calls the copy this instance names,
                # as a call with the example's inputs would (proposal 0024).
                ex._generic_instance = instance
                self._check_instance_bounds(generic, instance.type_args, ex.location)

    def _report_example_panic_form(self, ex: ExampleClause) -> bool:
        """E330: an example whose expected value is written as a panic.

        `-> panics` (when no `panics` is in scope), `-> panics "m"`, and
        `-> panic` or `-> panic(...)` naming the builtin are all spellings of
        the 0.7 draft `panics` form (proposal 0017). The fix rewrites them to
        it; a `panic(...)` whose message is not a string literal gets none.
        Returns whether the example was reported.
        """
        output = ex.output_expr
        builtin_panic = self._identifier_resolves_to_builtin("panic", self.global_env)
        # The fix replaces the text from the end of the inputs up to `upto`
        # with " panics..."; no fix when either is unknown. `upto` is the end
        # of the expected value, so the edit takes the parentheses around a
        # call or its message with it: `-> (panic(("m")))` is one value.
        text: str | None = None
        upto: SourceLocation | None = None
        message: str | None = None
        unquoted = False  # `panic(e)`: the message is not a literal
        if isinstance(output, Identifier) and output.name == "panics":
            if (
                ex.panic_message is None
                and self.global_env.lookup("panics") is not None
            ):
                return False
            message = ex.panic_message
            if message is None:
                text, upto = "panics", _expected_value_end(ex, output)
            else:
                # `-> panics "m"`, a word and a string: only the arrow goes.
                text, upto = "", output.location
        elif isinstance(output, Identifier) and output.name == "panic":
            if not builtin_panic:
                return False
            text, upto = "panics", _expected_value_end(ex, output)
        elif (
            isinstance(output, FunctionCall)
            and isinstance(output.function, Identifier)
            and output.function.name == "panic"
        ):
            if not builtin_panic:
                return False
            literal = _literal_panic_message(output)
            unquoted = literal is None
            if literal is not None:
                message = literal.value
                text = f"panics {_geno_source_string(message)}"
                upto = _expected_value_end(ex, output)
        else:
            return False

        zero_input = (
            isinstance(ex.input_expr, TupleExpr)
            and not ex.input_expr.elements
            and ex.input_expr.location == ex.location
        )
        form = "panics" if message is None else f"panics {_geno_string(message)}"
        written = f"example {_example_inputs_text(ex, zero_input)} {form}"
        if unquoted:
            written += ", optionally followed by the message as a string literal"
        fixes: tuple[Fix, ...] = ()
        start = ex.inputs_end_location
        if text is not None and upto is not None and start is not None:
            lead = " () " if zero_input else " "
            title = f"() {form}" if zero_input else form
            fixes = (
                Fix(
                    f"Write '{title}'",
                    (
                        TextEdit(
                            start.line,
                            start.column,
                            upto.line,
                            upto.column,
                            lead + text,
                        ),
                    ),
                ),
            )
        self._error(
            f"An example that expects a panic is written without an arrow: {written}",
            ex.arrow_location or ex.location,
            ErrorCode.TYPE_EXAMPLE_PANIC_FORM,
            fixes,
        )
        return True

    def _check_statement(self, stmt: Statement, env: TypeEnv) -> None:
        """Type check a statement."""
        stmt_type = type(stmt)
        if stmt_type is LetStatement:
            self._check_let_statement(cast(LetStatement, stmt), env)
        elif stmt_type is VarStatement:
            self._check_var_statement(cast(VarStatement, stmt), env)
        elif stmt_type is TupleDestructureStatement:
            self._check_tuple_destructure(cast(TupleDestructureStatement, stmt), env)
        elif stmt_type is PatternDestructureStatement:
            self._check_pattern_destructure(
                cast(PatternDestructureStatement, stmt), env
            )
        elif stmt_type is AssignStatement:
            self._check_assign_statement(cast(AssignStatement, stmt), env)
        elif stmt_type is IndexAssignStatement:
            self._check_index_assign_statement(cast(IndexAssignStatement, stmt), env)
        elif stmt_type is FieldAssignStatement:
            self._check_field_assign_statement(cast(FieldAssignStatement, stmt), env)
        elif stmt_type is IfStatement:
            self._check_if_statement(cast(IfStatement, stmt), env)
        elif stmt_type is WhileStatement:
            self._check_while_statement(cast(WhileStatement, stmt), env)
        elif stmt_type is ForStatement:
            self._check_for_statement(cast(ForStatement, stmt), env)
        elif stmt_type is MatchStatement:
            self._check_match_statement(cast(MatchStatement, stmt), env)
        elif stmt_type is ReturnStatement:
            self._check_return_statement(cast(ReturnStatement, stmt), env)
        elif stmt_type is BreakStatement:
            if self._loop_depth == 0:
                self._error("'break' outside of loop", stmt.location)
        elif stmt_type is ContinueStatement:
            if self._loop_depth == 0:
                self._error("'continue' outside of loop", stmt.location)
        elif stmt_type is ExpressionStatement:
            expr_stmt = cast(ExpressionStatement, stmt)
            self._discarded_call = expr_stmt.expression
            expression_type = self._check_expression(expr_stmt.expression, env)
            expr_stmt._diverges = isinstance(expression_type, NeverType)
            self._statement_types[id(stmt)] = expression_type
            if not self._effect_inference_depth:
                expr_stmt._unused = self._unused_value(expr_stmt, expression_type, env)
        elif stmt_type is AssertStatement:
            assert_stmt = cast(AssertStatement, stmt)
            expr_type = self._check_expression(assert_stmt.expression, env)
            if not isinstance(expr_type, TypeVar) and not self._usable_as(
                expr_type, BoolType
            ):
                self._error(
                    f"Assert expression must be Bool, got {expr_type}",
                    stmt.location,
                )

    def _unused_value(
        self, stmt: ExpressionStatement, value_type: Type, env: TypeEnv
    ) -> UnusedValue | None:
        """What the warning about a dropped value asks of this scope."""
        if isinstance(value_type, (UnitType, NeverType, AnyType, TypeVar)):
            return None
        from .typed_lints import place_root, updated_place

        place, new_type = updated_place(stmt.expression, value_type)
        root = None if place is None else place_root(place)
        if (
            place is None
            or root is None
            or not isinstance(place._resolved_type, Type)
            or not self._types_strictly_compatible(place._resolved_type, new_type)
        ):
            place = None
        scope = None if root is None else env.binding_scope(root)
        returned = self.current_return_type
        return UnusedValue(
            place=place,
            assignable=root is not None and env.is_mutable(root),
            captured=scope is not None and self._capture_path(scope) is not None,
            declared_by_let=scope is not None and root in scope.let_locations,
            returnable=(
                returned is not None
                and not isinstance(returned, UnitType)
                and self._types_strictly_compatible(returned, value_type)
            ),
            propagates=(
                isinstance(returned, ResultType)
                and isinstance(value_type, ResultType)
                and self._types_strictly_compatible(
                    returned.err_type, value_type.err_type
                )
            ),
        )

    def _report_missing_return(self, defn: FunctionDef) -> None:
        """A function body that can end without returning its value.

        A body that ends with an expression of the return type, or an `if` or
        `match` of them, is the implicit return of Rust, Ruby and Scala: the
        fix writes `return`.
        """
        values = self._ending_values(defn.body)
        if values:
            last = defn.body[-1]
            whole = values == [last] or self._reads_as_expression(last)
            targets = [last] if whole else values
            where = ""
            if values != [last]:
                block = "'match'" if isinstance(last, MatchStatement) else "'if'"
                where = f", here before {f'the {block}' if whole else 'each value'}"
            self._error(
                f"Function '{defn.name}' ends with a value it does not return: "
                f"Geno returns with 'return'{where}",
                targets[0].location,
                fixes=(
                    insert_fix(
                        "Add 'return'", [(stmt.location, "return ") for stmt in targets]
                    ),
                ),
            )
            return
        ends_with_match = bool(defn.body) and isinstance(defn.body[-1], MatchStatement)
        self._error(
            f"Function '{defn.name}' may not return a value on all paths: end it with "
            + (
                "a return, or every arm of its last 'match' with one"
                if ends_with_match
                else "a return, or give the last 'if' an 'else' that returns"
            ),
            defn.location,
        )

    def _ending_values(self, body: Sequence[Statement]) -> list[Statement]:
        """The expression statements that ``body`` ends with on the paths that
        do not return; none if one of them is no value of the return type."""
        last = body[-1] if body else None
        if last is None or self.current_return_type is None:
            return []
        if isinstance(last, ExpressionStatement):
            value = self._statement_types.get(id(last), _ANY_TYPE)
            fits = not isinstance(value, AnyType) and self._types_strictly_compatible(
                self.current_return_type, value
            )
            return [last] if fits else []
        values: list[Statement] = []
        for branch in _branches(last):
            if not self._definitely_returns(branch):
                ending = self._ending_values(branch)
                if not ending:
                    return []
                values += ending
        return values

    def _reads_as_expression(self, stmt: Statement) -> bool:
        """Whether ``return`` may stand before the whole ``if`` or ``match``:
        each branch is one value, all of one type."""
        types: list[Type] = []
        pending = [stmt]
        while pending:
            statement = pending.pop()
            if isinstance(statement, ExpressionStatement):
                type_ = self._statement_types.get(id(statement), _ANY_TYPE)
                if not isinstance(type_, NeverType):
                    types.append(type_)
                continue
            if not isinstance(statement, IfStatement | MatchStatement):
                return False
            links = (
                else_if_chain(statement)
                if isinstance(statement, IfStatement)
                else [statement]
            )
            if any(link.label is not None for link in links):
                return False
            for branch in _branches(statement):
                if len(branch) != 1:
                    return False
                pending += branch
        return all(type_ == types[0] for type_ in types)

    def _record_binding(
        self,
        name: str,
        type_: Type,
        location: SourceLocation,
        env: TypeEnv | None = None,
    ) -> None:
        """Note a local binding for tools that asked for ``binding_types``."""
        if self.binding_types is not None:
            self.binding_types.append((location, name, type_))
            if env is not None:
                if env.binding_locations is None:
                    env.binding_locations = {}
                env.binding_locations[name] = location

    def _record_binding_use(self, name: str, use: SourceLocation, env: TypeEnv) -> None:
        """Note which binding a local's use resolves to, lexically."""
        scope = env.binding_scope(name)
        if scope is not None and scope.binding_locations is not None:
            binding = scope.binding_locations.get(name)
            if binding is not None:
                self.binding_uses.append((use, binding))

    def _record_field_use(
        self, name: str, location: SourceLocation | None, owner: UserType
    ) -> None:
        """Note the type whose field *name* means, for ``member_uses``."""
        if self.binding_types is not None and location is not None:
            info = self._user_type_info(owner)
            if info is not None:
                self.member_uses.append((location, info.json_constructor_scope, name))

    def _bind_local(
        self,
        name: str,
        type_: Type,
        env: TypeEnv,
        location: SourceLocation,
        *,
        mutable: bool = False,
    ) -> None:
        """Keep a same-block live binding's type invariant across redeclarations.

        Closures retain this cell, including its function effect contract.
        Shadowing may use another type until a closure captures that scope's
        existing lookup; replacing it afterward invalidates the closure.
        """
        previous = env.bindings.get(name)
        if not mutable and name in env.captured_mutations:
            self._error(
                f"Cannot make '{name}' immutable after a closure captured it "
                "for mutation",
                location,
            )
        if previous is None:
            previous = env.captured_types.get(name)
            if name in env.captured_global_calls:
                self._error(
                    f"Cannot shadow global callable '{name}' after a closure "
                    "captured it; declare the local binding before the closure",
                    location,
                )
        if previous is not None and not (
            self._types_strictly_compatible(previous, type_)
            and self._types_strictly_compatible(type_, previous)
        ):
            self._error(
                f"Cannot rebind '{name}' in the same scope from {previous} to "
                f"{type_}; existing bindings must retain their type and effects",
                location,
            )
        env.bind(name, type_, mutable=mutable)
        self._record_binding(name, type_, location, env)

    def _check_let_statement(self, stmt: LetStatement, env: TypeEnv) -> None:
        """Type check a let statement."""
        errors_before = len(self.errors)
        if stmt.type_annotation is not None:
            stmt.value._context_type = self._resolve_type(stmt.type_annotation)
        actual_type = self._check_expression(stmt.value, env)

        if stmt.type_annotation is not None:
            declared_type = self._resolve_type(stmt.type_annotation)
            stmt._expected_runtime_type = declared_type
            self._record_expected_runtime_type(stmt.value, declared_type)
            if not self._types_strictly_compatible(
                declared_type, actual_type
            ) and not self._misses_await(stmt.value, declared_type, actual_type):
                self._error(
                    f"Type mismatch in 'let {stmt.name}': {_mismatch(declared_type, actual_type, _DECLARED)}"
                    + self._lambda_effect_cause(
                        declared_type, actual_type, stmt.value, env
                    )
                    + self._mismatch_hint(declared_type, actual_type),
                    stmt.location,
                )
            self._bind_local(stmt.name, declared_type, env, stmt.location)
            env.let_locations[stmt.name] = stmt.location
        else:
            if self._left_open(actual_type, errors_before):
                self._open_type_error(
                    actual_type,
                    f"Cannot infer a concrete type for 'let {stmt.name}' from "
                    f"{actual_type}; add an explicit type annotation"
                    + _annotation_example("let", stmt.name, actual_type),
                    stmt.location,
                )
                actual_type = _ANY_TYPE
            # Type inference: use the type of the RHS expression
            self._bind_local(stmt.name, actual_type, env, stmt.location)
            env.let_locations[stmt.name] = stmt.location

    def _check_module_constant(self, defn: ModuleConstant) -> None:
        """Type check a module-level constant and bind it in module scope."""
        if defn.name in self._module_constants:
            self._error(
                f"Duplicate module constant: '{defn.name}'",
                defn.location,
                ErrorCode.TYPE_DUPLICATE_DEFINITION,
            )
            return

        if defn.name in self.trait_methods:
            # Both backends emit a trait dispatcher as a top-level function of
            # the method's name, which would overwrite the constant in Python
            # and fail to parse in JavaScript.
            self._report_dispatcher_name(defn.name, defn.location)
            return

        errors_before = len(self.errors)
        actual_type = self._check_expression(defn.value, self.global_env)

        if defn.type_annotation is not None:
            declared_type = self._resolve_type(defn.type_annotation)
            defn._expected_runtime_type = declared_type
            self._record_expected_runtime_type(defn.value, declared_type)
            if not self._types_strictly_compatible(declared_type, actual_type):
                self._error(
                    f"Type mismatch in 'let {defn.name}': {_mismatch(declared_type, actual_type, _DECLARED)}",
                    defn.location,
                )
            constant_type = declared_type
        else:
            if self._left_open(actual_type, errors_before):
                self._open_type_error(
                    actual_type,
                    f"Cannot infer a concrete type for 'let {defn.name}' from "
                    f"{actual_type}; add an explicit type annotation"
                    + _annotation_example("let", defn.name, actual_type),
                    defn.location,
                )
            constant_type = actual_type

        self._module_constants[defn.name] = constant_type
        self._bind_global_value(defn.name, constant_type)

    def _report_dispatcher_name(self, name: str, location: SourceLocation) -> None:
        self._error(
            f"Module constant '{name}' conflicts with a trait "
            f"dispatcher of the same name",
            location,
            ErrorCode.TYPE_DUPLICATE_DEFINITION,
        )

    def _bind_global_value(
        self, name: str, type_: Type, *, mutable: bool = False
    ) -> None:
        """Bind a value in module scope: a constant, or a name from the REPL."""
        self.global_env.bind(name, type_, mutable=mutable)
        # A function value does not inherit the hidden builtin's parameter names
        # or defaults merely because the constant has the same spelling.
        self.func_param_names.pop(name, None)
        self.func_default_counts.pop(name, None)
        self._ambiguous_reexports.pop(name, None)
        self._generic_functions.pop(name, None)
        self._user_defined_names.add(name)

    def _check_var_statement(self, stmt: VarStatement, env: TypeEnv) -> None:
        """Type check a var statement."""
        errors_before = len(self.errors)
        if stmt.type_annotation is not None:
            stmt.value._context_type = self._resolve_type(stmt.type_annotation)
        actual_type = self._check_expression(stmt.value, env)

        if stmt.type_annotation is not None:
            declared_type = self._resolve_type(stmt.type_annotation)
            stmt._expected_runtime_type = declared_type
            self._record_expected_runtime_type(stmt.value, declared_type)
            if not self._types_strictly_compatible(
                declared_type, actual_type
            ) and not self._misses_await(stmt.value, declared_type, actual_type):
                self._error(
                    f"Type mismatch in 'var {stmt.name}': {_mismatch(declared_type, actual_type, _DECLARED)}"
                    + self._lambda_effect_cause(
                        declared_type, actual_type, stmt.value, env
                    )
                    + self._mismatch_hint(declared_type, actual_type),
                    stmt.location,
                )
            self._bind_local(stmt.name, declared_type, env, stmt.location, mutable=True)
        else:
            if self._left_open(actual_type, errors_before):
                self._open_type_error(
                    actual_type,
                    f"Cannot infer a concrete type for 'var {stmt.name}' from "
                    f"{actual_type}; add an explicit type annotation"
                    + _annotation_example("var", stmt.name, actual_type),
                    stmt.location,
                )
                actual_type = _ANY_TYPE
            # Type inference: use the type of the RHS expression
            self._bind_local(stmt.name, actual_type, env, stmt.location, mutable=True)

    def _check_tuple_destructure(
        self, stmt: TupleDestructureStatement, env: TypeEnv
    ) -> None:
        """Type check a tuple destructuring statement."""
        if isinstance(stmt.type_annotation, InferredType):
            errors_before = len(self.errors)
            actual_type = self._check_expression(stmt.value, env)
            if self._has_type_vars(actual_type) or self._contains_any(actual_type):
                if self._left_open(actual_type, errors_before):
                    self._open_type_error(
                        actual_type,
                        "Cannot infer the element types of this tuple "
                        f"destructuring from {actual_type}; add a "
                        "type annotation, as in `let (a, b): (Int, String) = ...`",
                        stmt.location,
                    )
                self._bind_tuple_names(stmt, actual_type, env)
                return
            stmt.type_annotation._inferred = actual_type
            declared_type = actual_type
        else:
            declared_type = self._resolve_type(stmt.type_annotation)
            actual_type = self._check_as(stmt.value, declared_type, env)
        self._record_expected_runtime_type(stmt.value, declared_type)

        if not self._types_strictly_compatible(declared_type, actual_type):
            self._error(
                f"Type mismatch in tuple destructuring: {_mismatch(declared_type, actual_type, _DECLARED)}",
                stmt.location,
            )

        if not isinstance(declared_type, TupleType):
            if not self._already_reported(declared_type):
                self._error(
                    f"Tuple destructuring requires a tuple type, got {declared_type}",
                    stmt.location,
                )
        elif len(stmt.names) != len(declared_type.element_types):
            self._error(
                f"Tuple has {len(declared_type.element_types)} elements, "
                f"but destructuring has {len(stmt.names)} names",
                stmt.location,
            )
        self._bind_tuple_names(stmt, declared_type, env)

    def _bind_tuple_names(
        self, stmt: TupleDestructureStatement, value_type: Type, env: TypeEnv
    ) -> None:
        """Bind the names of a tuple destructuring, those without a type to Any.

        An error left them without one. They are declared all the same, so
        their uses add no "Undefined variable" error (or a rename fix).
        """
        types = value_type.element_types if isinstance(value_type, TupleType) else ()
        for index, name in enumerate(stmt.names):
            if name in stmt.names[:index]:
                self._duplicate_binding(name, stmt._name_locations[index])
                continue
            type_ = types[index] if index < len(types) else _ANY_TYPE
            self._bind_local(name, type_, env, stmt.location, mutable=stmt.mutable)

    def _check_pattern_destructure(
        self, stmt: PatternDestructureStatement, env: TypeEnv
    ) -> None:
        """Type check an irrefutable record destructuring statement."""
        if isinstance(stmt.type_annotation, InferredType):
            errors_before = len(self.errors)
            actual_type = self._check_expression(stmt.value, env)
            if self._has_type_vars(actual_type) or self._contains_any(actual_type):
                if self._left_open(actual_type, errors_before):
                    self._open_type_error(
                        actual_type,
                        "Cannot infer the type of this record destructuring "
                        f"from {actual_type}; add an explicit "
                        "type annotation",
                        stmt.location,
                    )
                self._bind_untyped_names(stmt.pattern, env, mutable=stmt.mutable)
                return
            stmt.type_annotation._inferred = actual_type
            declared_type = actual_type
        else:
            declared_type = self._resolve_type(stmt.type_annotation)
            actual_type = self._check_as(stmt.value, declared_type, env)
        self._record_expected_runtime_type(stmt.value, declared_type)

        if not self._types_strictly_compatible(declared_type, actual_type):
            self._error(
                f"Type mismatch in record destructuring: {_mismatch(declared_type, actual_type, _DECLARED)}",
                stmt.location,
            )

        if self._reject_duplicate_bindings(stmt.pattern, env, mutable=stmt.mutable):
            return

        # Verify irrefutability (single-constructor types & irrefutable subpatterns).
        self._check_irrefutable_pattern(
            stmt.pattern, declared_type, mutable=stmt.mutable
        )

        # Check pattern structure/types, normalize named fields, and bind variables.
        self._check_pattern(
            stmt.pattern, declared_type, env, stmt.location, mutable=stmt.mutable
        )

    def _reject_duplicate_bindings(
        self, pattern: Pattern, env: TypeEnv, *, mutable: bool = False
    ) -> bool:
        """Report a name that *pattern* binds twice, and bind its names to Any."""
        repeated = repeated_pattern_bindings(pattern)
        for binding in repeated:
            self._duplicate_binding(cast(str, binding.name), binding.location)
        if repeated:
            self._bind_untyped_names(pattern, env, mutable=mutable)
        return bool(repeated)

    def _duplicate_binding(self, name: str, location: SourceLocation) -> None:
        self._error(
            f"Duplicate binding '{name}' in a pattern; give each part its own name",
            location,
            ErrorCode.TYPE_DUPLICATE_DEFINITION,
        )

    def _check_irrefutable_pattern(
        self, pattern: Pattern, target_type: Type, *, mutable: bool
    ) -> None:
        """Report an error if *pattern* can fail to match values of *target_type*."""
        kw = "var" if mutable else "let"
        if isinstance(pattern, (WildcardPattern, VariablePattern)):
            return
        if isinstance(pattern, TuplePattern):
            if isinstance(target_type, TupleType):
                for elem_pat, elem_type in zip(
                    pattern.elements, target_type.element_types
                ):
                    self._check_irrefutable_pattern(
                        elem_pat, elem_type, mutable=mutable
                    )
            return
        if isinstance(pattern, ConstructorPattern):
            type_info: TypeDefInfo | None = None
            if isinstance(target_type, UserType):
                type_info = self._user_type_info(target_type)
            elif isinstance(target_type, OptionType):
                type_info = self.type_defs.get("Option")
            elif isinstance(target_type, ResultType):
                type_info = self.type_defs.get("Result")

            if type_info is None:
                return
            ctor_name, _in_scope = self._pattern_constructor(pattern, type_info)
            if ctor_name not in type_info.variants:
                return
            if len(type_info.variants) != 1:
                self._error(
                    f"Cannot destructure multi-variant type '{type_info.name}' "
                    f"with '{kw}' (pattern '{pattern.constructor}' is refutable); "
                    "use 'match' or 'if let' instead",
                    pattern.location,
                    ErrorCode.TYPE_PATTERN_MISMATCH,
                )
                return

            type_param_map: dict[str, Type] = {}
            if isinstance(target_type, UserType) and target_type.type_args:
                for param, arg in zip(type_info.type_params, target_type.type_args):
                    type_param_map[param] = arg
            fields = type_info.variants[ctor_name]
            if pattern.field_names is not None:
                field_map = dict(fields)
                for fname, subpat in zip(pattern.field_names, pattern.subpatterns):
                    ftype = field_map.get(fname)
                    if ftype is not None:
                        self._check_irrefutable_pattern(
                            subpat,
                            self._substitute_type_vars(ftype, type_param_map),
                            mutable=mutable,
                        )
            else:
                for subpat, (_fname, ftype) in zip(pattern.subpatterns, fields):
                    self._check_irrefutable_pattern(
                        subpat,
                        self._substitute_type_vars(ftype, type_param_map),
                        mutable=mutable,
                    )
            return

        self._error(
            f"Refutable pattern is not allowed in '{kw}' destructuring; "
            "use 'match' or 'if let' instead",
            pattern.location,
            ErrorCode.TYPE_PATTERN_MISMATCH,
        )

    def _check_assign_statement(self, stmt: AssignStatement, env: TypeEnv) -> None:
        """Type check an assignment statement."""
        # A check that stops at an error leaves the write unclassified, so
        # effect inference charges it (proposal 0019).
        self._set_write_classification(stmt, None)
        var_type = env.lookup(stmt.target)
        if var_type is None or self._names_function(stmt.target, env):
            self._check_undeclared_assignment(stmt, env)
            return

        if not env.is_mutable(stmt.target):
            fixes = self._declare_with_var_fixes(stmt.target, env)
            # A parameter, loop variable or pattern binding has no `let` to
            # change: say how to get a variable that can change.
            hint = (
                ""
                if fixes
                else f". Only a 'var' can be assigned; copy the value into one "
                f"first, as in var current = {stmt.target}"
            )
            self._error(
                f"Cannot assign to immutable variable: {stmt.target}{hint}",
                stmt.location,
                ErrorCode.TYPE_IMMUTABLE_ASSIGN,
                fixes,
            )
            return

        self._record_captured_binding(stmt.target, env, require_mutable=True)
        self._set_write_classification(
            stmt,
            _WriteClassification(
                root=stmt.target,
                locality=self._binding_locality(stmt.target, env),
            ),
        )
        value_type = self._check_as(stmt.value, var_type, env)
        stmt._expected_runtime_type = var_type
        self._record_expected_runtime_type(stmt.value, var_type)
        if not self._types_strictly_compatible(
            var_type, value_type
        ) and not self._misses_await(stmt.value, var_type, value_type):
            self._error(
                f"Type mismatch in assignment: {_mismatch(var_type, value_type)}"
                + self._lambda_effect_cause(var_type, value_type, stmt.value, env),
                stmt.location,
            )

    def _names_function(self, name: str, env: TypeEnv) -> bool:
        """Whether ``name`` means a function here, not a variable that holds one."""
        return (
            env.binding_scope(name) is self.global_env
            and isinstance(self.global_env.lookup(name), FuncType)
            and name not in self._module_constants
        )

    def _check_undeclared_assignment(self, stmt: AssignStatement, env: TypeEnv) -> None:
        """`total = 0` where nothing declares `total`, as Python declares it.

        Reported once per name and function: the name then has the value's
        type. The fix writes `var`; it is left out where the declaration
        would miss a use, which the block around it ends before.
        """
        name = stmt.target
        declared = self._undeclared_type(name)
        if declared is not None:
            value_type = self._check_expression(stmt.value, env)
            if not isinstance(declared, AnyType) and not (
                self._types_strictly_compatible(declared, value_type)
            ):
                self._error(
                    f"Type mismatch in assignment: {_mismatch(declared, value_type)}",
                    stmt.location,
                )
            return
        value_text = self._short_text(stmt.value)
        declaration = f"var {name} = {value_text}"
        block = _block_holding(self._unit_body, stmt)
        fixes: tuple[Fix, ...] = ()
        function = self._names_function(name, env)
        if function and _mentions(stmt.value, name):
            message = f"Use another name for a variable, as in var new_{name} = ..."
        elif _mentions(stmt.value, name):
            message = f"Declare it with a first value before this, as in var {name} = 0"
        elif _mentions(block, name) == _mentions(self._unit_body, name):
            message = f"Declare it with 'var': {declaration}"
            fixes = (insert_fix(f"Write '{declaration}'", [(stmt.location, "var ")]),)
        else:
            message = (
                "Declare it with 'var' before the block that assigns it, as in "
                f"{declaration}"
            )
        local_names: set[str] = set()
        scope: TypeEnv | None = env
        while scope is not None and scope is not self.global_env:
            local_names.update(scope.bindings)
            scope = scope.parent
        near = _closest_name(name, local_names)
        if near is not None and _likely_typo(name, near, local_names):
            message = f"Did you mean '{near}'? If it is a new variable: {declaration}"
            fixes = ()
        error = self._error(
            (
                f"'{name}' is a function, not a variable. {message}"
                if function
                else f"Undefined variable: {name}. {message}"
            ),
            stmt.location,
            ErrorCode.TYPE_UNDEFINED_VAR,
            fixes,
        )
        self._undeclared[name] = (error, _ANY_TYPE)
        value_type = self._check_expression(stmt.value, env)
        if not self._has_type_vars(value_type):
            self._undeclared[name] = (error, value_type)

    def _undeclared_type(self, name: str) -> Type | None:
        """The type of a variable this function assigns and never declares,
        once that is reported."""
        known = self._undeclared.get(name)
        if known is None:
            return None
        error, type_ = known
        # A quiet check takes back what it reports.
        return type_ if any(error is reported for reported in self.errors) else None

    @staticmethod
    def _short_text(expr: Expression) -> str:
        """A value as a one-line example of it shows it."""
        from .doc_generator import _render_expr

        text = _render_expr(expr)
        return text if len(text) <= 30 and "\n" not in text else "..."

    def _conversion_hint(
        self, name: str, argument_type: Type, location: SourceLocation | None
    ) -> tuple[str, tuple[Fix, ...]]:
        """The Geno conversion for ``int(x)``, ``float(x)`` or ``str(x)``.

        Which one depends on what is converted: ``int("42")`` parses and
        returns an Option, ``int(2.5)`` truncates.
        """
        target = _conversion_target(name)
        if target == "string":
            replacement = "to_string"
            fixes = (
                () if location is None else (replace_fix(location, name, replacement),)
            )
            return f" Did you mean '{replacement}'?", fixes
        if target == "int":
            if isinstance(argument_type, StringType):
                return (
                    " Parse text with parse_int, which returns an Option[Int]: "
                    "parse_int(s).unwrap_or(0), or match on Some/None",
                    (),
                )
            replacement = "float_to_int" if isinstance(argument_type, FloatType) else ""
        else:
            if isinstance(argument_type, StringType):
                return (
                    " Parse text with parse_float, which returns an "
                    "Option[Float]: parse_float(s).unwrap_or(0.0), or match on "
                    "Some/None",
                    (),
                )
            replacement = "int_to_float" if isinstance(argument_type, IntType) else ""
        if not replacement:
            return "", ()
        fixes = () if location is None else (replace_fix(location, name, replacement),)
        return f" Did you mean '{replacement}'?", fixes

    @staticmethod
    def _declare_with_var_fixes(name: str, env: TypeEnv) -> tuple[Fix, ...]:
        """The fix that declares the local ``let`` binding ``name`` with ``var``."""
        scope = env.binding_scope(name)
        location = None if scope is None else scope.let_locations.get(name)
        if location is None:
            return ()
        return (replace_fix(location, "let", "var", f"Declare '{name}' with 'var'"),)

    def _check_index_assign_statement(
        self, stmt: IndexAssignStatement, env: TypeEnv
    ) -> None:
        """Type check an index assignment: arr[i] = value."""
        self._set_write_classification(stmt, None)
        target_type = self._check_expression(stmt.target, env)
        classification = self._classify_container_write(stmt.target, env)
        index_type = self._check_expression(stmt.index, env)
        if isinstance(target_type, (ArrayType, VecType)):
            stmt.value._context_type = target_type.element_type
        elif isinstance(target_type, MutableMapType):
            stmt.value._context_type = target_type.value_type
        value_type = self._check_expression(stmt.value, env)

        root_name = self._assignment_root_name(stmt.target)
        if (
            root_name is not None
            and env.lookup(root_name) is not None
            and not env.is_mutable(root_name)
        ):
            fixes = self._declare_with_var_fixes(root_name, env)
            if isinstance(target_type, (ListType, MapType)):
                # A `var` would not help: these are immutable values.
                kind = "List" if isinstance(target_type, ListType) else "Map"
                rebuild = (
                    "xs.set_at(index: i, value: v)"
                    if kind == "List"
                    else "m.insert(key, value)"
                )
                hint = (
                    f". A {kind} is immutable: build a new one with {rebuild}, "
                    "or keep the elements in a collection that changes in place "
                    f"({'Array or Vec' if kind == 'List' else 'MutableMap'})"
                )
                fixes = ()
            elif not fixes:
                hint = (
                    ". Only a 'var' can be assigned; copy the value into one "
                    f"first, as in var current = {root_name}"
                )
            else:
                hint = ""
            self._error(
                f"Cannot assign index on immutable variable: {root_name}{hint}",
                stmt.location,
                ErrorCode.TYPE_IMMUTABLE_ASSIGN,
                fixes,
            )
            return

        if root_name is not None:
            self._record_captured_binding(root_name, env, require_mutable=True)
        if isinstance(target_type, (ArrayType, VecType, MutableMapType)):
            self._set_write_classification(stmt, classification)
        if isinstance(target_type, ArrayType):
            if not self._usable_as(index_type, IntType):
                self._error(f"Array index must be Int, got {index_type}", stmt.location)
            self._record_expected_runtime_type(stmt.value, target_type.element_type)
            if not self._types_strictly_compatible(
                target_type.element_type, value_type
            ):
                self._error(
                    f"Type mismatch: {_mismatch(target_type.element_type, value_type)}"
                    + self._lambda_effect_cause(
                        target_type.element_type, value_type, stmt.value, env
                    ),
                    stmt.location,
                )
        elif isinstance(target_type, VecType):
            if not self._usable_as(index_type, IntType):
                self._error(f"Vec index must be Int, got {index_type}", stmt.location)
            self._record_expected_runtime_type(stmt.value, target_type.element_type)
            if not self._types_strictly_compatible(
                target_type.element_type, value_type
            ):
                self._error(
                    f"Type mismatch: {_mismatch(target_type.element_type, value_type)}"
                    + self._lambda_effect_cause(
                        target_type.element_type, value_type, stmt.value, env
                    ),
                    stmt.location,
                )
        elif isinstance(target_type, MutableMapType):
            self._record_expected_runtime_type(stmt.index, target_type.key_type)
            if not self._types_strictly_compatible(target_type.key_type, index_type):
                self._error(
                    f"Map key type mismatch: {_mismatch(target_type.key_type, index_type)}",
                    stmt.location,
                )
            self._record_expected_runtime_type(stmt.value, target_type.value_type)
            if not self._types_strictly_compatible(target_type.value_type, value_type):
                self._error(
                    f"Map value type mismatch: {_mismatch(target_type.value_type, value_type)}"
                    + self._lambda_effect_cause(
                        target_type.value_type, value_type, stmt.value, env
                    ),
                    stmt.location,
                )
        else:
            if isinstance(target_type, MapType):
                hint = (
                    ": a Map is immutable, so build a new one, as in "
                    "m = m.insert(key, value)"
                )
            elif isinstance(target_type, ListType):
                hint = (
                    ": a List is immutable, so build a new one, as in "
                    "xs = xs.set_at(index: i, value: v), or keep the elements in "
                    "an Array (array_from_list) or a Vec to change them in place"
                )
            elif self._already_reported(target_type):
                return
            else:
                hint = ""
            self._error(
                f"Cannot use index assignment on {target_type} "
                f"(only Array, Vec, MutableMap){hint}",
                stmt.location,
            )

    def _check_field_assign_statement(
        self, stmt: FieldAssignStatement, env: TypeEnv
    ) -> None:
        """Type check a field assignment: obj.field = value."""
        self._set_write_classification(stmt, None)
        target_type = self._check_expression(stmt.target, env)
        classification = self._classify_container_write(stmt.target, env)

        if self._already_reported(target_type):
            self._check_expression(stmt.value, env)
            return
        if not isinstance(target_type, UserType):
            self._error(
                f"Cannot assign field '{stmt.field_name}' on type {target_type}",
                stmt.location,
            )
            return

        root_name = self._assignment_root_name(stmt.target)
        if (
            root_name is not None
            and env.lookup(root_name) is not None
            and not env.is_mutable(root_name)
        ):
            var_fixes = self._declare_with_var_fixes(root_name, env)
            first = "Declare it with 'var', or build" if var_fixes else "Build"
            self._error(
                f"Cannot assign field on immutable variable: {root_name}. "
                f"{first} an updated copy, as in "
                f"{root_name} with ({stmt.field_name}: ...)",
                stmt.location,
                ErrorCode.TYPE_IMMUTABLE_ASSIGN,
                var_fixes,
            )
            return

        if root_name is not None:
            self._record_captured_binding(root_name, env, require_mutable=True)
        field_types, missing_variants = self._resolved_variant_field_types(
            target_type,
            stmt.field_name,
        )
        if field_types:
            stmt.value._context_type = field_types[0][1]
        value_type = self._check_expression(stmt.value, env)
        variant_count = len(field_types) + len(missing_variants)
        if missing_variants and variant_count > 1:
            self._error(
                f"Field '{stmt.field_name}' does not exist on all variants "
                f"of '{target_type.name}' (missing on: "
                f"{', '.join(missing_variants)}); use pattern matching "
                f"to update variant-specific fields",
                stmt.location,
                ErrorCode.TYPE_UNKNOWN_FIELD,
            )
            return
        if not field_types:
            self._error(
                f"No field '{stmt.field_name}' on type {target_type.name}",
                stmt.location,
                ErrorCode.TYPE_UNKNOWN_FIELD,
            )
            return

        self._record_field_use(stmt.field_name, stmt._name_location, target_type)
        expected_field_type = self._consistent_field_type(
            target_type,
            stmt.field_name,
            field_types,
            stmt.location,
        )
        if expected_field_type is None:
            return

        self._set_write_classification(stmt, classification)
        self._record_expected_runtime_type(stmt.value, expected_field_type)
        if not self._types_strictly_compatible(expected_field_type, value_type):
            self._error(
                f"Type mismatch: field '{stmt.field_name}' {_mismatch(expected_field_type, value_type, 'expects {}, got {}')}"
                + self._lambda_effect_cause(
                    expected_field_type, value_type, stmt.value, env
                ),
                stmt.location,
            )

    def _assignment_root_name(self, expr: Expression) -> str | None:
        """Return the root binding name for chained mutation targets."""
        if isinstance(expr, Identifier):
            return cast(str, expr.name)
        if isinstance(expr, FieldAccess):
            return self._assignment_root_name(expr.target)
        if isinstance(expr, IndexAccess):
            return self._assignment_root_name(expr.target)
        return None

    def _check_if_statement(self, stmt: IfStatement, env: TypeEnv) -> None:
        """Type check an if statement and the `else if` chain it starts."""
        chain = else_if_chain(stmt)
        for link in chain:
            cond_type = self._check_expression(link.condition, env)
            cond_type = self._await_result(link.condition, cond_type, alone=True)
            if not self._usable_as(cond_type, BoolType):
                self._error(
                    f"If condition must be Bool, got {cond_type}"
                    + _condition_hint(cond_type),
                    link.location,
                )

            then_env = env.child()
            for s in link.then_body:
                self._check_statement(s, then_env)

        else_env = env.child()
        for s in chain[-1].else_body:
            self._check_statement(s, else_env)

    def _check_while_statement(self, stmt: WhileStatement, env: TypeEnv) -> None:
        """Type check a while statement."""
        cond_type = self._check_expression(stmt.condition, env)
        cond_type = self._await_result(stmt.condition, cond_type, alone=True)
        if not self._usable_as(cond_type, BoolType):
            self._error(
                f"While condition must be Bool, got {cond_type}"
                + _condition_hint(cond_type),
                stmt.location,
            )

        body_env = env.child()
        self._loop_depth += 1
        for s in stmt.body:
            self._check_statement(s, body_env)
        self._loop_depth -= 1

    def _check_for_statement(self, stmt: ForStatement, env: TypeEnv) -> None:
        """Type check a for statement."""
        iterable_type = self._check_expression(stmt.iterable, env)
        iterable_type = self._await_result(stmt.iterable, iterable_type, alone=True)

        if not isinstance(iterable_type, (ListType, ArrayType)):
            if not self._already_reported(iterable_type):
                self._error(
                    f"For loop requires List or Array, got {iterable_type}"
                    f"{_iteration_hint(iterable_type)}",
                    stmt.location,
                )
            elem_type: Type = AnyType()
        else:
            elem_type = iterable_type.element_type

        if isinstance(stmt.var_type, InferredType):
            stmt.var_type._inferred = elem_type
        declared_type = self._resolve_type(stmt.var_type)
        if not self._types_strictly_compatible(declared_type, elem_type):
            self._error(
                _mismatch(
                    declared_type,
                    elem_type,
                    "For variable type {} doesn't match list element type {}",
                ),
                stmt.location,
            )

        self._record_iterated_type(stmt.iterable, iterable_type, declared_type)

        body_env = env.child()
        body_env.bind(stmt.variable, declared_type)
        self._record_binding(stmt.variable, declared_type, stmt.location, body_env)

        self._loop_depth += 1
        for s in stmt.body:
            self._check_statement(s, body_env)
        self._loop_depth -= 1

    def _record_iterated_type(
        self, iterable: Expression, iterable_type: Type, declared_type: Type
    ) -> None:
        """`for x: Float in [1, 2]` iterates over Floats (#137)."""
        if not isinstance(iterable_type, (ListType, ArrayType)):
            return
        shape = self._promotion_shape(
            ListType(declared_type), ListType(iterable_type.element_type)
        )
        if shape is None:
            return
        if isinstance(iterable_type, ListType):
            self._record_expected_runtime_type(iterable, ListType(declared_type))
        else:
            # The array stays an array of Int; the loop walks a widened copy.
            iterable._float_promotion = shape

    def _check_match_statement(self, stmt: MatchStatement, env: TypeEnv) -> None:
        """Type check a match statement."""
        scrutinee_type = self._check_scrutinee(stmt, env)
        errors_before = len(self.errors)

        for arm in stmt.arms:
            arm_env = env.child()
            if not self._reject_duplicate_bindings(arm.pattern, arm_env):
                self._check_pattern(arm.pattern, scrutinee_type, arm_env, arm.location)

            if arm.guard is not None:
                guard_type = self._check_expression(arm.guard, arm_env)
                guard_type = self._await_result(arm.guard, guard_type, alone=True)
                if not self._usable_as(guard_type, BoolType):
                    self._error(
                        f"Match guard must be Bool, got {guard_type}", arm.location
                    )

            for s in arm.body:
                self._check_statement(s, arm_env)

        if not self._pattern_mismatch_since(errors_before):
            self._check_pattern_exhaustiveness(scrutinee_type, stmt)
            self._note_unreachable_arms(stmt, scrutinee_type, env)

    def _note_unreachable_arms(
        self, node: MatchStatement | MatchExpr, scrutinee_type: Type, env: TypeEnv
    ) -> None:
        """Keep what the warning about an arm that never runs has to say."""
        if self._effect_inference_depth or isinstance(
            scrutinee_type, (AnyType, NeverType, TypeVar)
        ):
            return
        arms = node.arms
        found = list(self._find_unreachable_arms(scrutinee_type, arms))
        node._unreachable_arms = ()
        if not found:
            return
        unreachable = {index for index, _cover in found}
        scrutinee = node.scrutinee
        ignored = {scrutinee.name} if isinstance(scrutinee, Identifier) else set()
        notes: list[UnreachableArm] = []

        def misread_in(arm: MatchArm) -> Iterator[tuple[VariablePattern, str | None]]:
            return self._misread_names(arm.pattern, scrutinee_type, ignored, env)

        for index, cover in found:
            arm = arms[index]
            # An or-pattern is one arm per alternative, all at its location.
            alternatives = [
                other
                for other in range(len(arms))
                if arms[other].location is arm.location
            ]
            whole = all(other in unreachable for other in alternatives)
            if whole and index != alternatives[0]:
                continue
            covering = None if cover is None else arms[cover]
            misread: list[tuple[VariablePattern, str | None]] = []
            if covering is not None:
                misread += misread_in(covering)
                if misread and misread[0][1] is not None:
                    # The same slip in the other arms, for a fix that settles all.
                    misread += (
                        name
                        for other in arms
                        if other is not covering
                        for name in misread_in(other)
                        if name[1] is not None
                    )
            notes.append(
                UnreachableArm(
                    location=arm.location if whole else arm.pattern.location,
                    alternative=not whole,
                    covered_by=covering,
                    misread=tuple(misread),
                )
            )
        node._unreachable_arms = tuple(notes)

    def _misread_names(
        self, pattern: Pattern, type_: Type, ignored: set[str], env: TypeEnv
    ) -> Iterator[tuple[VariablePattern, str | None]]:
        """The variables of *pattern* that read as something else: a constructor
        in another case (``red``), which comes along, or a variable in scope.
        """
        cases = self._constructor_cases_for_type(type_) or []
        if isinstance(pattern, VariablePattern):
            wanted = pattern.name.replace("_", "").lower()
            for constructor, fields in cases if len(cases) > 1 else ():
                if constructor.replace("_", "").lower() == wanted:
                    yield pattern, f"{constructor}(...)" if fields else constructor
                    return
            bound = None if pattern.name in ignored else env.lookup(pattern.name)
            if (
                bound is not None
                and not isinstance(bound, (FuncType, ModuleType))
                and (
                    self._types_compatible(bound, type_)
                    or self._types_compatible(type_, bound)
                )
            ):
                yield pattern, None
            return
        parts: list[tuple[Pattern, Type]] = []
        if isinstance(pattern, TuplePattern) and isinstance(type_, TupleType):
            parts = list(zip(pattern.elements, type_.element_types))
        elif isinstance(pattern, ListPattern) and isinstance(type_, ListType):
            parts = [(element, type_.element_type) for element in pattern.elements]
        elif isinstance(pattern, ConstructorPattern):
            name = pattern._resolved_constructor or pattern.constructor
            parts = list(zip(pattern.subpatterns, dict(cases).get(name, ())))
        for part, part_type in parts:
            yield from self._misread_names(part, part_type, ignored, env)

    def _check_scrutinee(self, match: MatchStatement | MatchExpr, env: TypeEnv) -> Type:
        """The type that the patterns of ``match`` are for."""
        type_ = self._check_expression(match.scrutinee, env)
        if all(
            isinstance(arm.pattern, (WildcardPattern, VariablePattern))
            for arm in match.arms
        ):
            return type_
        return self._await_result(match.scrutinee, type_, alone=True)

    def _pattern_mismatch_since(self, errors_before: int) -> bool:
        """Whether a pattern failed to type-check after ``errors_before`` errors.

        Such a match is not checked for exhaustiveness: what its arms cover is
        unknown, and the pattern's error already names the problem.
        """
        return any(
            error.error_code is ErrorCode.TYPE_PATTERN_MISMATCH
            for error in self.errors[errors_before:]
        )

    def _comparison_hint(self, left: Type, right: Type) -> str:
        """``o == 5``: an Option compares with ``Some(5)``."""
        for option, other in ((left, right), (right, left)):
            if isinstance(option, OptionType) and self._types_compatible(
                option.value_type, other
            ):
                return ". Compare with Some(value), as in option == Some(5)"
            if isinstance(option, ResultType) and self._types_compatible(
                option.ok_type, other
            ):
                return ". Compare with Ok(value), as in result == Ok(5)"
        if isinstance(left, StringType) or isinstance(right, StringType):
            return ". Convert the other value with to_string(...) to compare text"
        return ""

    def _mismatch_hint(self, expected: Type, actual: Type) -> str:
        """What turns a value of type ``actual`` into the ``expected`` one.

        Only for the mismatches that have one usual cure: wrapping a value in
        ``Some``/``Ok``, returning ``Err``, taking the value out of an Option
        or a Result, or converting to text.
        """
        if isinstance(actual, AnyType) or isinstance(expected, AnyType):
            return ""
        if isinstance(expected, OptionType) and self._types_compatible(
            expected.value_type, actual
        ):
            return ". Wrap the value in Some(...), as in Some(value)"
        if isinstance(expected, ResultType):
            if self._types_compatible(expected.ok_type, actual):
                return ". Wrap the value in Ok(...), as in Ok(value)"
            if self._types_compatible(expected.err_type, actual):
                return ". Return an error as Err(...), as in Err(message)"
        if isinstance(actual, OptionType) and self._types_compatible(
            expected, actual.value_type
        ):
            return (
                ". The Option may be None: take its value with "
                "value.unwrap_or(default) or a match on Some/None"
            )
        if isinstance(actual, ResultType) and self._types_compatible(
            expected, actual.ok_type
        ):
            return (
                ". The Result may be an Err: take its value with "
                "value.unwrap_or(default) or a match on Ok/Err"
            )
        if isinstance(expected, StringType) and isinstance(
            actual, (IntType, FloatType, BoolType)
        ):
            return ". Convert it with to_string(value), or write an f-string"
        return ""

    @staticmethod
    def _int_argument_hint(
        expected: Type, actual: Type, slots: Sequence[tuple[Expression | None, Type]]
    ) -> str:
        """The cure for `[0.5].fold(0, fn(acc, x) -> acc + x)`: start from `0.0`.

        *slots* are the call's arguments, each with its parameter's type.
        """
        if (
            isinstance(expected, FuncType)
            and isinstance(expected.return_type, TypeVar)
            and isinstance(actual, FuncType)
            and isinstance(actual.return_type, FloatType)
        ):
            for value, type_ in slots:
                if isinstance(value, IntegerLiteral) and type_ == expected.return_type:
                    return (
                        f". The argument {value.value} makes it Int: write "
                        f"{value.value}.0 for a Float"
                    )
        return ""

    def _check_return_statement(self, stmt: ReturnStatement, env: TypeEnv) -> None:
        """Type check a return statement."""
        if self.current_return_type is None:
            self._error("Return outside of function", stmt.location)
            return

        if self._lambda_return_types is None:
            stmt.value._context_type = self.current_return_type
        value_type = self._check_expression(stmt.value, env)
        if self._lambda_return_types is not None:
            # Collecting return types for block lambda inference
            self._lambda_return_types.append((stmt.value, value_type))
            return

        stmt._expected_runtime_type = self.current_return_type
        self._record_expected_runtime_type(stmt.value, self.current_return_type)
        if not self._types_strictly_compatible(
            self.current_return_type, value_type
        ) and not self._misses_await(stmt.value, self.current_return_type, value_type):
            hint = self._mismatch_hint(self.current_return_type, value_type)
            if not hint and isinstance(self.current_return_type, UnitType):
                hint = (
                    ". This function declares no result: write 'return' alone, "
                    f"or declare one, as in -> {value_type}"
                )
            self._error(
                f"Return type mismatch: {_mismatch(self.current_return_type, value_type)}"
                + self._lambda_effect_cause(
                    self.current_return_type, value_type, stmt.value, env
                )
                + hint,
                stmt.location,
            )

    def _check_typed_json_call(
        self, expr: FunctionCall, name: str, callee: Identifier, env: TypeEnv
    ) -> Type:
        """Check `json_decode`, `json_encode` or `json_encode_pretty`.

        These are type-directed (proposal 0021): the call is checked here and
        its codec is built in `_settle_typed_json_calls`, once the context
        has had the chance to say which type a `json_decode` produces.
        """
        param_names = ["value", "indent"] if name == "json_encode_pretty" else ["value"]
        if name == "json_decode":
            param_names = ["text"]
        arguments = expr.arguments
        self._validate_special_builtin_named_args(arguments, param_names, expr.location)
        ordered: dict[str, Expression] = {}
        positional = [n for n in param_names if n not in {a.name for a in arguments}]
        for argument in arguments:
            argument_type = self._check_expression(argument.value, env)
            slot = argument.name if argument.name in param_names else None
            if slot is None and argument.name is None and positional:
                slot = positional.pop(0)
            if slot is None or slot in ordered:
                continue
            ordered[slot] = argument.value
            wanted: Type | None = (
                _STRING_TYPE
                if slot == "text"
                else _INT_TYPE
                if slot == "indent"
                else None
            )
            if wanted is not None and not self._types_compatible(wanted, argument_type):
                self._error(
                    f"Argument '{slot}' type mismatch: {_mismatch(wanted, argument_type)}",
                    argument.value.location,
                )
        if len(ordered) != len(param_names):
            missing = [n for n in param_names if n not in ordered]
            self._error(
                f"{name} is missing its argument{'s' if len(missing) > 1 else ''}: "
                + ", ".join(missing),
                expr.location,
                ErrorCode.TYPE_WRONG_ARITY,
            )
        expr._json_codec = None
        self._typed_json_callees.add(id(callee))
        expr._json_target = None
        expr._json_value = ordered.get("value")
        self._typed_json_calls.append(expr)
        if name != "json_decode":
            return _STRING_TYPE
        if expr._type_argument is not None:
            target = self._resolve_type(expr._type_argument)
            expr._json_target = target
            return ResultType(target, _STRING_TYPE)
        # Fresh for each call: two calls in one expression, as in a tuple,
        # may decode different types. A lambda's body is checked again.
        previous = expr._resolved_type
        if isinstance(previous, ResultType) and isinstance(previous.ok_type, TypeVar):
            return previous
        return ResultType(self._fresh_type_var(), _STRING_TYPE)

    def _record_json_target(self, expr: Expression, target: Type) -> None:
        """Let the context say which type a `json_decode` call produces."""
        if (
            isinstance(expr, FunctionCall)
            and expr._resolved_builtin_name == "json_decode"
            and expr._json_target is None
            and not self._has_type_vars(target)
            and not self._contains_any(target)
        ):
            expr._json_target = target

    def _settle_typed_json_calls(self) -> None:
        """Build the codec of every typed-JSON call, or say why it has none."""
        calls = list({id(call): call for call in self._typed_json_calls}.values())
        names = list({id(name): name for name in self._typed_json_names}.values())
        callees = self._typed_json_callees
        self._typed_json_calls = []
        self._typed_json_names = []
        self._typed_json_callees = set()
        for used in names:
            if id(used) in callees:
                continue
            # The type it works on is the call's: a function value has none.
            self._error(
                f"'{used.name}' can only be called directly, because the type "
                "it works on is the call's; to pass it as a function, wrap the "
                f"call in a lambda, as in fn(x: ...) -> {used.name}(x)",
                used.location,
                ErrorCode.TYPE_JSON_FORM,
            )
        if not calls:
            return
        codec_defs = {**self.type_defs, **self._scoped_type_defs}
        for call in calls:
            name = cast(str, call._resolved_builtin_name)
            if name == "json_decode":
                target = call._json_target
                if target is None:
                    self._open_type_error(
                        call._resolved_type,
                        "Cannot tell which type json_decode produces here; name "
                        "it, as in json_decode[User](text), or give the result a "
                        "type, as in `let user: User = json_decode(text)?`",
                        call.location,
                        ErrorCode.TYPE_GENERIC_INFERENCE,
                    )
                    continue
            else:
                value = call._json_value
                target = getattr(value, "_resolved_type", None)
                if not isinstance(target, Type):
                    continue
                if self.errors and self._contains_any(target):
                    continue  # an error in the value is already reported
            try:
                call._json_codec = build_codec(
                    target, codec_defs, encoding=name != "json_decode"
                )
            except JsonTypeError as error:
                verb = "decode" if name == "json_decode" else "encode"
                self._error(
                    f"{name} cannot {verb} this type: {error}",
                    call.location,
                    ErrorCode.TYPE_JSON_FORM,
                )

    def _promotion_shape(self, expected: Type, actual: Type | None) -> Any:
        """Where a value of type *actual* holds Ints *expected* has as Floats."""
        return promotion_shape(expected, actual, self._variant_field_types)

    def _variant_field_types(self, type_: UserType) -> Variants:
        """The constructors of *type_* with the types its fields have in it."""
        info = self._user_type_info(type_)
        if info is None:
            return {}
        arguments = dict(zip(info.type_params, type_.type_args))
        return {
            constructor: [
                (name, self._apply_substitutions(field_type, arguments))
                for name, field_type in fields
            ]
            for constructor, fields in info.variants.items()
        }

    def _record_expected_runtime_type(self, expr: Expression, expected: Type) -> None:
        """Attach concrete contextual types used by backend lowering."""
        if self._reopens(expr._expected_runtime_type, expected):
            return
        expr._expected_runtime_type = expected
        if isinstance(expr, PropagateExpr):
            # `let user: User = json_decode(text)?` decodes a User.
            self._record_json_target(expr.operand, expected)
        elif isinstance(expected, ResultType):
            self._record_json_target(expr, expected.ok_type)
        if getattr(expr, "_generic_target", None) is not None:
            self._record_generic_value_instance(expr, expected)
        if isinstance(expr, FunctionCall):
            self._settle_generic_call(expr, expected)
        if (isinstance(expr, ListComprehension) and isinstance(expected, ListType)) or (
            isinstance(expr, (ConstructorCall, TypeIdentifier))
            and isinstance(expected, UserType)
        ):
            expr._float_promotion = None  # its parts are widened, below
        elif not (expected._facts or type_facts(expected)).converts:
            expr._float_promotion = None  # no Float in it
        elif not isinstance(
            expr,
            (IntegerLiteral, ListLiteral, MapLiteral, TupleExpr, ListComprehension),
        ):
            # Where an existing Int value lands in a Float slot, record how
            # deep the backends must widen it (#137).  Literals widen their
            # own elements.
            actual = getattr(expr, "_resolved_type", None)
            if (
                isinstance(expr, LambdaExpr)
                and not expr._propagates
                and isinstance(expected, FuncType)
                and isinstance(actual, FuncType)
            ):
                # What a lambda returns is widened where it returns, below.
                actual = replace(actual, return_type=expected.return_type)
            elif isinstance(expr, Identifier) and expr._trait_parameter is not None:
                # Any impl may run, and one may return Int for the trait's Float.
                actual = replace(cast(FuncType, actual), return_type=_ANY_TYPE)
            expr._float_promotion = self._promotion_shape(expected, actual)

        if type(expr) in _LEAF_EXPRS:
            return  # no part of it has a type of its own
        if not isinstance(expr, (FunctionCall, PlaceholderExpr, Pipeline)):
            for part, part_type in self._parts(expr, expected):
                self._record_expected_runtime_type(part, part_type)
        if isinstance(expr, LambdaExpr) and isinstance(expected, FuncType):
            # A lambda typed `(Int) -> Float` returns a Float (#137).
            for return_stmt in _block_returns(expr.block_body or []):
                return_stmt._expected_runtime_type = expected.return_type
            return

        if isinstance(expr, FunctionCall):
            function_type = getattr(expr.function, "_resolved_type", None)
            output_type = getattr(expr, "_resolved_type", None)
            if isinstance(function_type, FuncType) and isinstance(output_type, Type):
                substitutions: dict[str, Type] = {}
                # A call whose type was settled has settled its arguments.
                if self._has_type_vars(output_type) and (
                    self._types_compatible_with_subs(
                        output_type, expected, substitutions
                    )
                ):
                    for call_argument in expr.arguments:
                        argument_expected = getattr(
                            call_argument.value, "_expected_runtime_type", None
                        )
                        if isinstance(argument_expected, Type):
                            self._record_expected_runtime_type(
                                call_argument.value,
                                self._apply_substitutions(
                                    argument_expected, substitutions
                                ),
                            )
                    self._settle_callee(expr.function, substitutions)
            return
        if isinstance(expr, Pipeline):
            self._settle_pipeline(expr, len(expr.stages), expected)
            return
        if isinstance(expr, WithExpr) and isinstance(expected, UserType):
            type_info = self._user_type_info(expected)
            if type_info is None:
                return
            substitutions = dict(zip(type_info.type_params, expected.type_args))
            field_types = {
                name: self._substitute_type_vars(field_type, substitutions)
                for fields in type_info.variants.values()
                for name, field_type in fields
            }
            for field_name, value in expr.updates:
                update_field_type = field_types.get(field_name)
                if update_field_type is not None:
                    self._record_expected_runtime_type(value, update_field_type)
            return

        self._settle_operands(expr, expected)

    def _parts(
        self, expr: Expression, expected: Type
    ) -> Iterable[tuple[Expression, Type]]:
        """What *expr* makes its value from (``_made_from``), if it is *expected*.

        Each part comes with the type it then has.
        """
        if type(expr) is ConstructorCall:
            return self._constructor_parts(cast(ConstructorCall, expr), expected)
        if type(expr) is FunctionCall:
            call = cast(FunctionCall, expr)._generic_call
            return () if call is None else self._call_parts(call, expected)
        if type(expr) is PlaceholderExpr:
            return self._piped_parts(cast(PlaceholderExpr, expr), expected)
        if type(expr) is Pipeline:
            # Its value is the one that its last stage would pipe on.
            last = PlaceholderExpr(location=expr.location)
            last._piped_stage = cast(Pipeline, expr).stages[-1]
            last._resolved_type = last._piped_stage._resolved_type
            return [(last, expected)]
        types: Iterable[Type] = ()
        if type(expr) is MatchExpr:
            types = repeat(expected)
        elif isinstance(expected, ListType):
            if type(expr) in (ListLiteral, ListComprehension):
                types = repeat(expected.element_type)
        elif isinstance(expected, TupleType):
            if type(expr) is TupleExpr and len(expr.elements) == len(
                expected.element_types
            ):
                types = expected.element_types
        elif isinstance(expected, MapType):
            if type(expr) is MapLiteral:
                types = cycle((expected.key_type, expected.value_type))
        elif isinstance(expected, FuncType):
            if type(expr) is LambdaExpr:
                types = repeat(expected.return_type)
        else:
            return ()
        return zip(_made_from(expr), types)

    def _constructor_parts(
        self, expr: ConstructorCall, expected: Type
    ) -> Iterable[tuple[Expression, Type]]:
        """The arguments of a constructor call of type *expected*."""
        if expr.argument_names is not None and expr.argument_order is None:
            return ()
        known = self._constructed_type(expected)
        if known is None:
            return ()
        info, type_arguments = known
        fields = info.variants.get(expr._resolved_constructor or expr.constructor)
        if fields is None:
            return ()
        order = expr.argument_order or range(len(expr.arguments))
        return [
            (expr.arguments[index], self._substitute_type_vars(type_, type_arguments))
            for index, (_, type_) in zip(order, fields)
            if index != -1
        ]

    def _call_parts(
        self, call: _GenericCall, expected: Type
    ) -> Iterable[tuple[Expression, Type]]:
        """The arguments of a generic call whose result has type *expected*."""
        subs = self._type_arguments_for(call, expected)
        if subs is None:
            return ()
        return [
            (value, self._apply_substitutions(type_, subs))
            for value, type_ in call.slots
            if value is not None
        ]

    def _piped_parts(
        self, expr: PlaceholderExpr, expected: Type
    ) -> Iterable[tuple[Expression, Type]]:
        """What a piped value of type *expected* is made from.

        That is the value the pipeline starts with, or the arguments of the
        stage before.
        """
        if expr._piped_value is not None:
            return [(expr._piped_value, expected)]
        stage = expr._piped_stage
        if stage is None:
            return ()
        if stage._call is not None:
            return [(stage._call, expected)]
        if stage._generic_call is None:
            return ()
        return self._call_parts(stage._generic_call, expected)

    def _type_arguments_for(
        self, call: _GenericCall, expected: Type
    ) -> dict[str, Type] | None:
        """What the type variables of a call are if it gives an *expected*.

        The result decides those that it names, the arguments the others.
        """
        result = call.function_type.return_type
        named: dict[str, Type] = {}
        self._match_variables(result, expected, named)
        subs = {**call.subs, **named}
        if not self._types_strictly_compatible(
            expected, self._apply_substitutions(result, subs)
        ) or any(
            self._has_type_vars(self._apply_substitutions(type_, subs))
            for _, type_ in call.slots
        ):
            return None
        return subs

    def _constructed_type(
        self, type_: Type
    ) -> tuple[TypeDefInfo, dict[str, Type]] | None:
        """The definition of a type with constructors, and its type arguments."""
        if isinstance(type_, OptionType):
            return self.type_defs["Option"], {"T": type_.value_type}
        if isinstance(type_, ResultType):
            return self.type_defs["Result"], {
                "T": type_.ok_type,
                "E": type_.err_type,
            }
        info = self._user_type_info(type_) if isinstance(type_, UserType) else None
        if info is None:
            return None
        return info, dict(zip(info.type_params, cast(UserType, type_).type_args))

    def _fits(self, expr: Expression, expected: Type) -> bool:
        """Whether *expr*, which has been checked, can have the type *expected*.

        What it makes a value from can settle on another type than it has
        alone: `Box(1)` is a `Box[Int]`, and can be a `Box[Float]`. A
        variable that holds a `Box[Int]` cannot.
        """
        type_ = expr._resolved_type
        if not isinstance(type_, Type) or self._types_strictly_compatible(
            expected, type_
        ):
            return True
        if self._has_type_vars(expected) and self._types_compatible(expected, type_):
            return True
        if isinstance(expr, LambdaExpr) and (
            expr._propagates
            or not isinstance(type_, FuncType)
            or not isinstance(expected, FuncType)
            or not self._types_strictly_compatible(
                expected, replace(type_, return_type=expected.return_type)
            )
        ):
            return False
        return self._makes(expr, expected)

    def _makes(self, expr: Expression, expected: Type) -> bool:
        """Whether the parts of *expr* make a value of type *expected*."""
        parts = list(self._parts(expr, expected))
        return bool(parts) and all(self._fits(part, type_) for part, type_ in parts)

    def _retype(self, expr: Expression, expected: Type) -> None:
        """Give *expr* the type *expected*, which it ``_fits``."""
        type_ = expr._resolved_type
        if isinstance(type_, Type) and not self._types_compatible(expected, type_):
            self._remake(expr, type_, expected)

    def _remake(self, expr: Expression, type_: Type, expected: Type) -> None:
        """Make *expr*, of type *type_*, a value of type *expected* instead."""
        # A later check of this expression alone finds the same type.
        expr._context_type = expr._resolved_type = expected
        if isinstance(expr, LambdaExpr):
            expr._resolved_type = replace(
                cast(FuncType, type_), return_type=cast(FuncType, expected).return_type
            )
        parts = list(self._parts(expr, expected))
        for part, part_type in parts:
            self._retype(part, part_type)
        stage = expr._piped_stage if isinstance(expr, PlaceholderExpr) else None
        call = None
        if isinstance(expr, FunctionCall):
            call = expr._generic_call
        elif stage is not None:
            stage._resolved_type = expected
            call = stage._generic_call
        if call is not None:
            subs = self._type_arguments_for(call, expected)
            assert subs is not None  # it ``_fits``
            if isinstance(expr, FunctionCall):
                function = expr.function
                self._settle_called(function, call.function_type, subs, expr.location)
            else:
                assert stage is not None
                self._settle_stage(stage, call, subs)
        if isinstance(expr, (FunctionCall, PlaceholderExpr)):
            for part, part_type in parts:
                self._record_expected_runtime_type(part, part_type)

    def _as_expected(
        self, expr: Expression, type_: Type, mismatches: Sequence[TypeError] = ()
    ) -> Type:
        """The type of *expr*, which alone has type *type_*, in its place.

        What it makes its value from decides first. Where that gives a type its
        place does not accept, and the parts can have the types that the place
        asks for, it has the expected type: `Box(1)` is a `Box[Float]` in
        `let b: Box[Float] = Box(1)`. *mismatches* are the errors reported
        between its parts, which are then none.
        """
        context = expr._context_type
        if context is None or self._has_type_vars(context):
            return type_
        if not mismatches and (
            type(context) in _SIMPLE_LEAF_TYPES
            or not (
                (context._facts or type_facts(context)).converts
                or (type_._facts or type_facts(type_)).converts
            )
            or self._types_strictly_compatible(context, type_)
        ):
            return type_
        if not self._makes(expr, context):
            return type_
        for error in mismatches:
            self.errors.remove(error)
        self._remake(expr, type_, context)
        self._record_expected_runtime_type(expr, context)
        self._remade = expr, type_
        return cast(Type, context)

    def _joined(self, left: Type, right: Type, *, widest: bool = True) -> Type | None:
        """The type that a value of either type has: Int and Float give Float.

        It is found part by part, so `(Int, Float)` and `(Float, Int)` give
        `(Float, Float)`. A parameter of a function goes the other way
        (*widest* is false): what both functions take. Where values are held
        in place, as in an `Array[Int]`, the result is only a candidate, which
        a value made for it can have (``_fits``).
        """
        if _is_fresh_placeholder(left):
            return right
        if _is_fresh_placeholder(right):
            return left
        if self._types_strictly_compatible(left, right):
            return left if widest else right
        if self._types_strictly_compatible(right, left):
            return right if widest else left
        if type(left) is not type(right):
            return None
        if isinstance(left, FuncType) and isinstance(right, FuncType):
            one_has_all = left.effects <= right.effects or right.effects <= left.effects
            if len(left.param_types) != len(right.param_types) or not one_has_all:
                return None
            taken = [
                self._joined(one, other, widest=not widest)
                for one, other in zip(left.param_types, right.param_types)
            ]
            result = self._joined(left.return_type, right.return_type, widest=widest)
            if result is None or None in taken:
                return None
            return replace(
                left,
                param_types=tuple(cast("list[Type]", taken)),
                return_type=result,
                effects=(
                    left.effects | right.effects
                    if widest
                    else left.effects & right.effects
                ),
            )
        children, others = type_children(left), type_children(right)
        if (
            children is None
            or others is None
            or len(children[0]) != len(others[0])
            or (
                isinstance(left, UserType)
                and isinstance(right, UserType)
                and (left.name, left.definition_scope)
                != (right.name, right.definition_scope)
            )
        ):
            return None
        joined = [
            self._joined(one, other, widest=widest)
            for one, other in zip(children[0], others[0])
        ]
        if None in joined:
            return None
        return children[1](tuple(cast("list[Type]", joined)))

    def _generic_target(
        self, expr: Expression, env: TypeEnv
    ) -> GenericSignature | None:
        """Return the generic function *expr* names, if it names one.

        A local binding that shadows the function makes this ``None``.
        """
        if isinstance(expr, Identifier):
            target = self._generic_functions.get(expr.name)
            scope = self._name_env(expr, env).binding_scope(expr.name)
            if target is None or scope is not self.global_env:
                return None
            return target
        if isinstance(expr, FieldAccess) and isinstance(
            expr.target, (Identifier, TypeIdentifier)
        ):
            namespace = expr.target.name
            if not isinstance(env.lookup(namespace), ModuleType):
                return None
            if env.binding_scope(namespace) is not self.global_env:
                return None
            return self._module_generic_functions.get(namespace, {}).get(
                expr.field_name
            )
        return None

    def _refer_to_generic(
        self, expr: Expression, target: GenericSignature, type_: Type
    ) -> Type:
        """The type of *expr*, which names the generic function *target*.

        Its effects include those of the instance recorded for *expr* by an
        earlier check.
        """
        expr._generic_target = target
        self._generic_value_refs.append(expr)
        effects = self._bound_effects(expr)
        if not effects or not isinstance(type_, FuncType):
            return type_
        return dataclasses.replace(type_, effects=type_.effects | effects.keys())

    def _bound_effects(self, expr: Expression) -> dict[str, str]:
        """The effects that the types chosen at *expr*, a generic function, add.

        The function's type has the effects of the impls its own module sees.
        Each effect comes with the method that has it, for a diagnostic.
        """
        target, instance = expr._generic_target, expr._generic_instance
        effects: dict[str, str] = {}
        if target is None or instance is None:
            return effects
        for call in target.bound_calls:
            arg = instance.type_args[call.parameter]
            # The function being checked is itself charged where it is called
            # with a type for its type parameter (``_record_bound_calls``).
            if call.module is None or not isinstance(arg, UserType):
                continue
            for impl in self._impls_run_by(call.module, call.trait, arg):
                method = impl.get(call.method)
                for effect in method.effects if method is not None else ():
                    effects.setdefault(effect, f"method '{call.method}' of {arg}")
        return effects

    def _record_bound_calls(self, functions: Iterable[FunctionDef]) -> None:
        """Record the bound calls of this module's checked generic functions.

        A function also has those of each generic function its body passes a
        type parameter on to.
        """
        names = {
            defn.name: (
                defn.type_params,
                [n for n in _walk(defn) if isinstance(n, (Identifier, FieldAccess))],
            )
            for defn in functions
            if defn.type_param_bounds
        }
        callers: dict[str, dict[str, None]] = {name: {} for name in names}
        for name, (_, nodes) in names.items():
            for node in nodes:
                target = node._generic_target
                if target and target.module is None and target.name in callers:
                    callers[target.name][name] = None
        calls: dict[str, tuple[BoundCall, ...]] = dict.fromkeys(names, ())
        pending = dict.fromkeys(names)
        while pending:
            name, _ = pending.popitem()
            type_params, nodes = names[name]
            found: dict[BoundCall, None] = {}
            for node in nodes:
                if isinstance(node, Identifier) and node._trait_parameter:
                    index = type_params.index(node._trait_parameter)
                    assert node._trait is not None
                    found[BoundCall(index, None, node._trait, node.name)] = None
                target, instance = node._generic_target, node._generic_instance
                if target is None or instance is None:
                    continue
                own = target.module is None and target.name in calls
                for call in calls[target.name] if own else target.bound_calls:
                    arg = instance.type_args[call.parameter]
                    if isinstance(arg, TypeParam):
                        index = type_params.index(arg.name)
                        found[dataclasses.replace(call, parameter=index)] = None
            if len(found) != len(calls[name]):
                calls[name] = tuple(found)
                pending.update(callers[name])
        for name, bound_calls in calls.items():
            self._generic_functions[name] = dataclasses.replace(
                self._generic_functions[name], bound_calls=bound_calls
            )

    @staticmethod
    def _generic_instance(
        target: GenericSignature,
        subs: Mapping[str, Type],
        prefix: str = "",
    ) -> GenericInstance:
        return GenericInstance(
            module=target.module,
            name=target.name,
            type_params=target.type_params,
            type_args=tuple(
                TypeChecker._apply_substitutions(TypeVar(prefix + param), dict(subs))
                for param in target.type_params
            ),
        )

    def _satisfies_bound(self, type_: Type, bound: str, module: str | None) -> bool:
        """Return whether *type_* meets a type parameter bound.

        *module* defines the function that declares the bound, or is ``None``
        for the module being checked.
        """
        if isinstance(type_, (AnyType, NeverType, TypeVar)):
            return True
        if module is not None and bound not in BUILTIN_BOUNDS:
            return self._satisfies_imported_bound(type_, bound, module)
        if isinstance(type_, TypeParam):
            return type_.has_bound(bound)
        if bound == "Num":
            return isinstance(type_, (IntType, FloatType))
        if bound == "Ord":
            return isinstance(type_, (IntType, FloatType, StringType, BytesType))
        if bound == "Hash":
            return self._is_hashable_type(type_)
        return self._impl_for(bound, type_) is not None

    def _satisfies_imported_bound(self, type_: Type, bound: str, module: str) -> bool:
        """Whether *type_* meets the bound *bound*, a trait of *module*.

        A trait cannot be imported, and a call in *module* runs its own impl
        or else another module's, of a trait with the same name. Such an impl
        meets the bound when its methods have the types *module* expects.
        """
        summary = self._module_summaries[module]
        required = summary.traits.get(bound)
        if required is None:
            return True  # reported as E322 where the function is defined
        if isinstance(type_, TypeParam):
            return type_.has_bound(bound) and self._own_trait_fits(bound, module)
        if not isinstance(type_, UserType):
            return False
        if (bound, type_.name, type_.definition_scope) in summary.impls:
            return True
        impls = self._impls_run_by(module, bound, type_)
        return bool(impls) and all(
            self._methods_fit(required, impl, type_) for impl in impls
        )

    def _impls_run_by(
        self, module: str, trait_name: str, type_: UserType
    ) -> list[dict[str, FuncType]]:
        """The impls for *type_* that a call through *module*'s trait can run."""
        key = (trait_name, type_.name, type_.definition_scope)
        summary = self._module_summaries.get(module)
        if summary is not None and key in summary.impls:
            return [summary.impls[key]]
        impls = [
            s.impls[key] for s in self._module_summaries.values() if key in s.impls
        ]
        own = self._impl_for(trait_name, type_)
        if own is not None:
            impls.append(own)
        return impls

    def _own_trait_fits(self, trait_name: str, module: str) -> bool:
        """Whether this module's trait can stand for *module*'s of the same name."""
        trait_def = self.trait_defs.get(trait_name)
        required = self._module_summaries[module].traits.get(trait_name)
        if trait_def is None or required is None:
            return False
        with self._allow_trait_self_type():
            methods = self._method_types(trait_def.methods)
        return self._methods_fit(required, methods, None)

    def _methods_fit(
        self,
        required: Mapping[str, FuncType],
        methods: Mapping[str, FuncType],
        self_type: UserType | None,
    ) -> bool:
        """Whether *methods* can be called as the trait methods *required*.

        *self_type* is what ``Self`` means in *methods*, if it is a type. The
        rules are those between an impl and its trait (``_check_impl_def``).
        """
        for name, expected in required.items():
            actual = methods.get(name)
            if actual is None or len(actual.param_types) != len(expected.param_types):
                return False
            if self_type is not None:
                expected = cast(
                    FuncType, self._substitute_trait_self(expected, self_type)
                )
            if not self._types_strictly_compatible(
                expected.return_type, actual.return_type
            ) or not all(
                self._types_strictly_compatible(left, right)
                and self._types_strictly_compatible(right, left)
                for left, right in zip(expected.param_types, actual.param_types)
            ):
                return False
        return True

    def _check_instance_bounds(
        self,
        target: GenericSignature,
        type_args: Sequence[Type],
        location: SourceLocation,
    ) -> None:
        """Report each type argument that misses a bound of its parameter."""
        for index, (param, arg) in enumerate(zip(target.type_params, type_args)):
            for bound in target.bounds_of(index):
                is_trait = bound not in BUILTIN_BOUNDS
                if is_trait and target.module is None and bound not in self.trait_defs:
                    continue  # reported as E322 where the function is defined
                if is_trait and (
                    bound in self._lost_impls
                    or (isinstance(arg, UserType) and arg.name in self._lost_impls)
                ):
                    continue  # The impl that says so has an error of its own.
                if self._satisfies_bound(arg, bound, target.module):
                    continue
                if is_trait and target.module is not None:
                    hint = self._imported_bound_hint(bound, arg, target.module)
                else:
                    hint = _bound_hint(bound, arg)
                self._error(
                    f"Type {arg} does not satisfy the bound "
                    f"'{bound}' on type parameter {param} of '{target.name}'{hint}",
                    location,
                    ErrorCode.TYPE_UNSATISFIED_BOUND,
                )

    def _imported_bound_hint(self, bound: str, type_: Type, module: str) -> str:
        """``_bound_hint`` for the trait *bound* of *module*."""
        if not isinstance(type_, (UserType, TypeParam)):
            return ""
        hint = _bound_hint(bound, type_)
        if self._own_trait_fits(bound, module):
            return hint
        module = module_display_name(module)
        if bound in self.trait_defs:
            return (
                f"; the bound means trait {bound} of module {module}, and the "
                f"trait {bound} of this module has other methods"
            )
        return (
            f"{hint}, after repeating trait {bound} of module {module} in this "
            "one: a trait cannot be imported"
        )

    def _record_generic_value_instance(self, expr: Expression, expected: Type) -> None:
        """Instantiate a generic function used as a value from its context."""
        target = expr._generic_target
        signature = getattr(expr, "_resolved_type", None)
        if target is None or not isinstance(signature, FuncType):
            return
        # Rename the signature's variables apart from any left in *expected*,
        # which may come from a builtin signature that also says "T".
        prefix = "__ref_"
        fresh = self._freshen_type_vars(signature, prefix)
        subs: dict[str, Type] = {}
        if not self._types_compatible_with_subs(expected, fresh, subs):
            return
        instance = self._generic_instance(target, subs, prefix)
        previous = getattr(expr, "_generic_instance", None)
        if (
            previous is not None
            and any(self._has_type_vars(arg) for arg in instance.type_args)
            and not any(self._has_type_vars(arg) for arg in previous.type_args)
        ):
            # A less specific context never undoes a settled instantiation.
            return
        expr._generic_instance = instance

    def _settle_generic_call(
        self, call: FunctionCall | PipelineStage, expected: Type
    ) -> None:
        """Settle the type arguments of a generic call from its result context.

        In `let f: (String) -> String = incrementer()` only the annotation
        decides `T`, after the call itself was checked, so the instance is
        updated and its bounds are checked again.
        """
        callee = call.function
        target = getattr(callee, "_generic_target", None)
        instance = getattr(callee, "_generic_instance", None)
        result = getattr(call, "_resolved_type", None)
        if target is None or instance is None or not isinstance(result, Type):
            return
        unsettled = sum(self._has_type_vars(arg) for arg in instance.type_args)
        if not unsettled:
            return
        # Rename the call's open variables apart from any left in *expected*.
        prefix = "__result_"
        mapping: dict[str, TypeVar] = {}
        fresh_result = self._freshen_type_vars(result, prefix, mapping)
        # An earlier context may have left some open, already renamed.
        mapping.update({var.name: var for var in list(mapping.values())})
        subs: dict[str, Type] = {}
        if not self._types_compatible_with_subs(fresh_result, expected, subs):
            return
        type_args = tuple(
            self._apply_substitutions(
                self._freshen_type_vars(arg, prefix, mapping), subs
            )
            for arg in instance.type_args
        )
        if sum(self._has_type_vars(arg) for arg in type_args) >= unsettled:
            return
        callee._generic_instance = GenericInstance(
            module=instance.module,
            name=instance.name,
            type_params=instance.type_params,
            type_args=type_args,
        )
        self._check_instance_bounds(target, type_args, call.location)

    def _dedupe_errors(self) -> None:
        """Report an error once even when checked code was duplicated.

        An or-pattern arm's body is checked once per alternative, so a
        mistake inside it would otherwise be reported once per alternative.
        A pattern matched against a type that nothing has decided is not
        reported beside the error that says so where the type comes from.
        """

        def key(error: TypeError) -> tuple[str, int, int, str]:
            at = error.location
            return str(at.filename), at.line, at.column, error.message

        seen = {
            key(error)
            for error, open_type in self._open_pattern_errors
            if open_type in self._reported_open_types
        }
        unique: list[TypeError] = []
        for error in self.errors:
            if key(error) not in seen:
                seen.add(key(error))
                unique.append(error)
        self.errors = unique

    def _check_generic_value_refs(self) -> None:
        """Require every generic function used as a value to be instantiated."""
        refs = list({id(expr): expr for expr in self._generic_value_refs}.values())
        self._generic_value_refs = []
        # A binding like `let f = show` already reports that its own type
        # cannot be inferred; one diagnostic per line is enough.
        reported_lines = {
            (error.location.filename, error.location.line) for error in self.errors
        }
        for expr in refs:
            if getattr(expr, "_generic_callee", False):
                continue
            if (expr.location.filename, expr.location.line) in reported_lines:
                continue
            instance = getattr(expr, "_generic_instance", None)
            if instance is not None and not any(
                self._has_type_vars(arg) for arg in instance.type_args
            ):
                if expr._generic_target is not None:
                    self._check_instance_bounds(
                        expr._generic_target, instance.type_args, expr.location
                    )
                continue
            target = expr._generic_target
            if target is None:
                continue
            params = ", ".join(target.type_params)
            plural = "s" if len(target.type_params) > 1 else ""
            self._error(
                f"Cannot infer the type argument{plural} {params} of generic "
                f"function '{target.name}' used as a value; state the function "
                "type it is used at, for example in an annotated binding such as "
                f"`let f: (Int) -> Int = {target.name}`",
                expr.location,
                ErrorCode.TYPE_GENERIC_INFERENCE,
            )

    def _check_expression(self, expr: Expression, env: TypeEnv) -> Type:
        """Type check an expression and return its type."""
        known = self._known_receiver
        if known is not None and known[0] is expr and known[1] is env:
            return cast(Type, expr._resolved_type)
        if self._effect_reads is not None:
            if type(expr) is Identifier:
                self._effect_reads.add(expr.name)
            else:
                # Computed callees and initializer checks can themselves
                # perform inference, rewrite nodes or produce diagnostics.
                self._effect_reads = None
        kind = type(expr)
        if kind in _LEAF_EXPRS:
            result = expr._resolved_type = self._check_expression_inner(expr, env)
            return result
        check_front_end_deadline()
        context = expr._context_type
        if context is not None and kind in _CONTEXT_EXPRS:
            for part, type_ in self._parts(expr, context):
                part._context_type = type_
        result = self._bounded_type(
            self._check_expression_inner(expr, env), expr.location
        )
        if context is not None and kind in _MAKING_EXPRS:
            result = self._as_expected(expr, result)
        expr._resolved_type = result
        return result

    def _check_as(self, expr: Expression, expected: Type, env: TypeEnv) -> Type:
        """Type check *expr* where a value of type *expected* is wanted."""
        expr._context_type = expected
        return self._check_expression(expr, env)

    def _bounded_type(self, type_: Type, location: SourceLocation) -> Type:
        """*type_*, or the error type where it is too large to write out.

        Each `let b = (a, a)` doubles a type, so a few lines make one that no
        message, and nothing else that walks it, could get through.
        """
        if type(type_) in _SIMPLE_LEAF_TYPES:
            return type_
        facts = type_._facts or type_facts(type_)
        if facts.parts <= MAX_TYPE_PARTS and facts.levels <= MAX_TYPE_LEVELS:
            return type_
        if facts.has_any and self.errors:
            return _ANY_TYPE  # one with a part that has an error in it
        self._error(
            f"This type is too large: written out, {type_} has "
            + (
                f"more than {MAX_TYPE_PARTS} parts"
                if facts.parts > MAX_TYPE_PARTS
                else f"more than {MAX_TYPE_LEVELS} levels"
            )
            + ". Give a part of it a name, as in type Pair = Pair(first: Int, "
            "second: Int)",
            location,
        )
        return _ANY_TYPE

    def _check_expression_inner(self, expr: Expression, env: TypeEnv) -> Type:
        """Inner dispatch for expression type checking."""
        expr_type = type(expr)
        if expr_type is IntegerLiteral:
            return _INT_TYPE
        elif expr_type is FloatLiteral:
            return _FLOAT_TYPE
        elif expr_type is StringLiteral:
            return _STRING_TYPE
        elif expr_type is FStringExpr:
            fstring_expr = cast(FStringExpr, expr)
            for part in fstring_expr.parts:
                if not isinstance(part, str):
                    self._check_expression(part, env)
            return _STRING_TYPE
        elif expr_type is BooleanLiteral:
            return _BOOL_TYPE
        elif expr_type is Identifier:
            return self._check_identifier(cast(Identifier, expr), env)
        elif expr_type is TypeIdentifier:
            return self._check_type_identifier(cast(TypeIdentifier, expr), env)
        elif expr_type is ListLiteral:
            return self._check_list_literal(cast(ListLiteral, expr), env)
        elif expr_type is MapLiteral:
            return self._check_map_literal(cast(MapLiteral, expr), env)
        elif expr_type is BinaryOp:
            return self._check_binary_op(cast(BinaryOp, expr), env)
        elif expr_type is UnaryOp:
            return self._check_unary_op(cast(UnaryOp, expr), env)
        elif expr_type is FunctionCall:
            return self._check_function_call(cast(FunctionCall, expr), env)
        elif expr_type is IndexAccess:
            return self._check_index_access(cast(IndexAccess, expr), env)
        elif expr_type is FieldAccess:
            return self._check_field_access(cast(FieldAccess, expr), env)
        elif expr_type is Pipeline:
            return self._check_pipeline(cast(Pipeline, expr), env)
        elif expr_type is PlaceholderExpr:
            return cast(PlaceholderExpr, expr)._piped_type or _ANY_TYPE
        elif expr_type is LambdaExpr:
            return self._check_lambda(cast(LambdaExpr, expr), env)
        elif expr_type is ConstructorCall:
            return self._check_constructor_call(cast(ConstructorCall, expr), env)
        elif expr_type is TupleExpr:
            return self._check_tuple_expr(cast(TupleExpr, expr), env)
        elif expr_type is MatchExpr:
            return self._check_match_expr(cast(MatchExpr, expr), env)
        elif expr_type is TypedHole:
            typed_hole = cast(TypedHole, expr)
            return self._resolve_type(typed_hole.hole_type)
        elif expr_type is WithExpr:
            return self._check_with_expr(cast(WithExpr, expr), env)
        elif expr_type is PropagateExpr:
            return self._check_propagate_expr(cast(PropagateExpr, expr), env)
        elif expr_type is ListComprehension:
            return self._check_list_comprehension(cast(ListComprehension, expr), env)
        elif expr_type is AwaitExpr:
            return self._check_await_expr(cast(AwaitExpr, expr), env)
        else:
            self._error(
                f"Unknown expression type: {type(expr).__name__}", expr.location
            )
            return _ANY_TYPE

    @staticmethod
    def _env_names(env: TypeEnv) -> set[str]:
        """Collect all names visible in the type environment chain."""
        names: set[str] = set()
        cur: TypeEnv | None = env
        while cur is not None:
            names.update(cur.bindings.keys())
            cur = cur.parent
        return names

    def _all_constructors(self) -> set[str]:
        """Collect all known constructor names."""
        names = set(self._constructors)
        names.update(self._module_exports.keys())
        return names

    def _missing_import_hint(
        self, name: str, *, constructor: bool
    ) -> tuple[str, tuple[Fix, ...]]:
        """Suggest importing a module that exports the type or constructor *name*.

        Only the modules that this program's imports load are known here.
        """
        modules = [
            module
            for module, summary in self._import_summaries.items()
            # A module imported under another name keeps its types to itself.
            if self._imported_module_names.get(module, module) is not None
            # Only the package itself can import its private modules.
            and module == module_display_name(module)
            and (
                name in summary.reexported_constructors
                or self._find_constructor_owner(summary, name) is not None
                if constructor
                else name in summary.type_defs or name in summary.type_aliases
            )
        ]
        hint = _import_hint(name, {}, modules)
        if len(modules) != 1:
            return hint, ()
        alias = self._imported_module_names.get(modules[0])
        if alias is not None and not any(
            statement.items and module_display_name(statement.module_name) == modules[0]
            for statement in self._imports
        ):
            module = modules[0]
            return (
                f" It is in {module}, which this file imports as {alias}: add "
                f"import {module} ({name})",
                (self._import_fix(f"{module} ({name})"),),
            )
        return self._import_of(modules[0], name, hint)

    def _member_read_from(self, expr: Expression) -> str | None:
        """The name read from ``expr`` when it is written before a ``.``."""
        access = self._access_checked
        return access.field_name if access and access.target is expr else None

    def _check_identifier(self, expr: Identifier, env: TypeEnv) -> Type:
        """Type check an identifier."""
        if expr._written_name is not None:
            expr.name, expr._written_name = expr._written_name, None
            expr._global_callee = expr._builtin_callee = False
        if expr._context_type is not None:
            chosen = self._chosen_function(expr, env)
            if chosen is not None:
                return chosen
        lexical_env = env
        env = self._name_env(expr, env)
        if self._reject_ambiguous_import_use(expr.name, env, expr.location):
            return AnyType()
        type_ = env.lookup(expr.name)
        if isinstance(type_, FuncType) and type_.unavailable is not None:
            self._error(type_.unavailable, expr.location)
        if expr.name in self._undeclared and self._names_function(expr.name, env):
            return self._undeclared_type(expr.name) or type_ or _ANY_TYPE
        if type_ is None:
            if expr.name in self._target_rejected:
                self._error(self._target_rejected[expr.name], expr.location)
                return AnyType()
            undeclared = self._undeclared_type(expr.name)
            if undeclared is not None:
                return undeclared
            if self._is_lost(expr.name):
                return _ANY_TYPE
            removed = _removed_builtin_hint(expr.name)
            fixes: tuple[Fix, ...] = ()
            assigned = (
                expr is not self._stage_checked and expr.name in self._unit_assigned()
            )
            if expr.name in _NULL_NAMES:
                message = (
                    f"Geno has no '{expr.name}': an absent value is None, "
                    "of type Option[T]"
                )
                fixes = (replace_fix(expr.location, expr.name, "None"),)
            elif removed:
                message = f"Undefined variable: {expr.name}.{removed}"
            elif assigned:
                message = (
                    f"Undefined variable: {expr.name}. Declare it with a first "
                    f"value before this, as in var {expr.name} = 0"
                )
            elif expr.name == "pass":
                message = (
                    "Geno has no 'pass': an empty block needs no statement, and a "
                    "match arm that does nothing is written '| pattern -> ()'"
                )
                fixes = (replace_fix(expr.location, "pass", "()"),)
            elif expr.name == "this":
                message = (
                    "Geno has no 'this': a method names its receiver as its first "
                    "parameter, as in func area(self: Shape) -> Float, and reads "
                    "its fields as self.width"
                )
                if env.lookup("self") is not None:
                    fixes = (replace_fix(expr.location, "this", "self"),)
            else:
                hint, fixes = (
                    self._stage_name_hint(expr, env)
                    if expr is self._stage_checked
                    else _rename_fixes(expr.name, self._env_names(env), expr.location)
                )
                if (
                    expr.name in _FOREIGN_NAMES
                    and expr is not self._stage_checked
                    and expr.name.isalpha()
                    and expr.name.islower()
                    and expr.name not in _FUNCTION_ONLY_NAMES
                ):
                    fixes = ()
                if not fixes:
                    hint, fixes = self._misspelled_statement(expr) or (hint, fixes)
                message = f"Undefined variable: {expr.name}{'.' if hint else ''}{hint}"
                member = self._member_read_from(expr)
                module = _capitalized_module(expr.name) if member else None
                exported = module in _stdlib_function_modules().get(member or "", {})
                if module is not None and (exported or not hint):
                    # `math.sqrt(x)`; `path` alone is a variable's name.
                    message = (
                        f"Undefined variable: {expr.name}. Standard modules are "
                        f"capitalized: import {module}, then write {module}.name(...)"
                    )
                    fixes = (
                        (replace_fix(expr.location, expr.name, module),)
                        if exported
                        else ()
                    )
            if expr._shorthand_end is not None:
                # `f(widths:)` means `f(widths: widths)`: the label stays.
                fixes = tuple(
                    insert_fix(
                        f"Write '{expr.name}: {edit.text}'",
                        [(expr._shorthand_end, f" {edit.text}")],
                    )
                    for fix in fixes
                    for edit in fix.edits
                )
            error = self._error(
                message, expr.location, ErrorCode.TYPE_UNDEFINED_VAR, fixes
            )
            if assigned:
                self._undeclared[expr.name] = (error, _ANY_TYPE)
            return AnyType()
        if env is lexical_env:
            self._record_captured_binding(expr.name, env)
        if self.binding_types is not None and expr.location is not None:
            self._record_binding_use(expr.name, expr.location, env)
        if self._identifier_resolves_to_builtin(expr.name, env):
            expr._resolved_builtin_name = expr.name
            if expr.name in TYPED_JSON_BUILTINS:
                # Checked in _settle_typed_json_calls: only a callee is fine.
                self._typed_json_names.append(expr)
        target = self._generic_target(expr, env)
        if target is not None:
            return self._refer_to_generic(expr, target, type_)
        return type_

    def _chosen_function(self, expr: Identifier, env: TypeEnv) -> Type | None:
        """The type of a function that *expr* names as its place expects it.

        `area` stands for a function of each type that implements its trait, and
        `length` for one of lists, one of strings and so on. In
        `shapes.map(area)` the expected type says which: it is the one that a
        call with an argument of its first parameter's type means. ``None``
        leaves the name its own meaning.
        """
        expected = expr._context_type
        if not isinstance(expected, FuncType) or not expected.param_types:
            return None
        receiver = expected.param_types[0]
        expr._trait = None
        if self._may_name_trait_method(expr, env):
            for trait_name, _trait_def in self.trait_methods[expr.name]:
                method_type = self._trait_method_type(trait_name, expr.name, receiver)
                if method_type is not None:
                    self._bind_trait_callee(
                        expr, trait_name, method_type, receiver, env
                    )
                    return method_type
        type_ = env.lookup(expr.name)
        if (
            not isinstance(type_, FuncType)
            or env.binding_scope(expr.name) is not self.global_env
            or expr.name in self._ambiguous_imported_names
            or expr.name in self._ambiguous_reexports
            or isinstance(receiver, (AnyType, NeverType, TypeVar))
            or self._types_compatible_with_subs(
                expected, self._freshen_type_vars(type_, "__value_"), {}
            )
        ):
            return None
        builtin = self._builtin_method(expr.name, receiver)
        chosen = builtin and self._builtin_value_type(
            builtin, receiver, len(expected.param_types)
        )
        if builtin is None or not chosen:
            return None
        expr._written_name = expr.name
        expr.name = expr._resolved_builtin_name = builtin
        expr._global_callee = True
        expr._builtin_callee = builtin in self._user_defined_names
        return chosen

    def _builtin_value_type(
        self, name: str, receiver: Type, count: int
    ) -> FuncType | None:
        """The type of builtin *name* as a function of *count* parameters.

        *receiver* is the type of the first one.
        """
        if name == "length" and count == 1:
            return FuncType((receiver,), _INT_TYPE)
        if name == "sort" and count == 1:
            return FuncType((receiver,), receiver)
        if name == "range" and count in _OPTIONAL_ARGUMENT_COUNTS[name]:
            return FuncType((_INT_TYPE,) * count, ListType(_INT_TYPE))
        type_ = self._builtin_env.lookup(name)
        if isinstance(type_, FuncType) and len(type_.param_types) == count:
            return type_
        return None

    def _unit_assigned(self) -> set[str]:
        """The variables that the function or test block being checked assigns."""
        body, names = self._assigned_names
        if body is not self._unit_body:
            names = {
                node.target
                for node in _walk(self._unit_body)
                if isinstance(node, AssignStatement)
            }
            self._assigned_names = (self._unit_body, names)
        return names

    def _stage_name_hint(
        self, stage: Identifier, env: TypeEnv
    ) -> tuple[str, tuple[Fix, ...]]:
        """The hint for an undefined name used as a pipeline stage, and its fix.

        As for a method, what another language calls by the name counts only if
        the first argument has it: `get` is `unwrap` for an Option, not a Map.
        """
        name, receiver = stage.name, self._stage_receiver
        known = self._receiver_name_hint(name, receiver, stage.location, env)
        if known is not None:
            hint, fixes, method = known
            if method is not None:
                hint += f", or name its function here: {method}"
            return hint, fixes
        if name in _FOREIGN_NAMES:
            return "", ()
        return _rename_fixes(name, self._env_names(env), stage.location)

    def _receiver_name_hint(
        self,
        name: str,
        receiver: Type,
        location: SourceLocation | None,
        env: TypeEnv,
    ) -> tuple[str, tuple[Fix, ...], str | None] | None:
        """The hint and fix for an undefined function called on ``receiver``.

        The third part is the function behind a method of that name.
        """
        if isinstance(receiver, AnyType):
            return None
        method = self._method_target(name, receiver)
        if method is not None:
            hint = f" It is a method of {receiver}: write value.{name}(...)"
            return hint, (), method.name
        for target in _FOREIGN_NAMES.get(name, ()):
            method = self._method_target(target, receiver)
            if method is not None:
                function = method.name
                if env.binding_scope(target) is self.global_env:
                    function = target
                fixes = (
                    () if location is None else (replace_fix(location, name, function),)
                )
                return f" Did you mean '{function}'?", fixes, None
        return None

    def _argument_types(self, arguments: Sequence[CallArg], env: TypeEnv) -> list[Type]:
        """The types of an unknown function's arguments.

        A lambda that needs the function's parameter type has none.
        """
        return [
            _ANY_TYPE
            if self._needs_context(argument.value, env)
            else self._check_expression(argument.value, env)
            for argument in arguments
        ]

    def _undefined_call_hint(
        self,
        expr: FunctionCall,
        callee: Identifier,
        argument_types: Sequence[Type],
        env: TypeEnv,
    ) -> tuple[str, tuple[Fix, ...]]:
        """The hint for a call of an undefined function, and its fix.

        What another language's name means can depend on the first argument:
        `get` is `unwrap` for an Option and a function of Map for a Map.
        """
        name, location = callee.name, callee.location
        receiver = argument_types[0] if argument_types else _ANY_TYPE
        if name in _CONVERSION_NAMES and len(argument_types) == 1:
            hint, fixes = self._conversion_hint(name, receiver, location)
            if hint:
                return hint, fixes
        known = self._receiver_name_hint(name, receiver, location, env)
        imported, import_fixes, fits = self._function_import(
            expr, callee, argument_types
        )
        if name in _FOREIGN_NAMES and known is not None and known[1]:
            hint, fixes, _method = known
            return self._kept_meaning(
                expr, name, receiver, expr.arguments[1:], hint, fixes
            )
        hint = _removed_builtin_hint(name)
        renamed = _REMOVED_BUILTIN_RENAMES.get(name)
        if renamed is not None:
            return hint, (replace_fix(location, name, renamed),)
        if hint:
            return hint, ()
        if imported and (fits or known is None):
            return imported, import_fixes
        if known is not None:
            return known[0], known[1]
        constructor = name[:1].upper() + name[1:]
        if constructor != name and constructor in self._constructors:
            return (
                f" Constructors are capitalized: write {constructor}(...)",
                (replace_fix(location, name, constructor),),
            )
        if name in FUNCTION_HINTS:
            return f" {FUNCTION_HINTS[name]}", ()
        hint, fixes = _rename_fixes(name, self._env_names(env), location)
        # Without the first argument's type, what it means is not certain.
        return hint, () if argument_types and name in _FOREIGN_NAMES else fixes

    def _function_import(
        self,
        call: FunctionCall,
        callee: Identifier,
        argument_types: Sequence[Type],
    ) -> tuple[str, tuple[Fix, ...], bool]:
        """The hint to import the function ``call`` names, its fix, and whether
        some function of that name takes such arguments.

        The fix needs one module that has the name, and a call that fits it.
        """
        name = callee.name
        standard = _stdlib_function_modules().get(name, {})
        project = _project_functions(name, callee.location, self._project_module_index)
        imported = self._imported_module_names
        hint = _import_hint(name, imported, standard) or _import_hint(
            name, imported, project
        )
        found = {**standard, **project}
        fits = any(
            _may_call(defn, call.arguments, argument_types) for defn in found.values()
        )
        if not hint or not fits or len(found) != 1 or name in VAGUE_FUNCTION_NAMES:
            return hint, (), fits
        (module,) = found
        alias = imported.get(module)
        if alias is not None:
            return hint, (replace_fix(callee.location, name, f"{alias}.{name}"),), True
        return *self._import_of(module, name, hint), True

    def _import_of(
        self, module: str, name: str, hint: str
    ) -> tuple[str, tuple[Fix, ...]]:
        """``hint`` and the fix that adds the import of ``name`` from ``module``.

        A selective import of that module takes the name in its list.
        """
        for statement in self._imports:
            if (
                statement.items
                and not statement.exported
                and module_display_name(statement.module_name) == module
            ):
                last = statement.items[-1]
                start = last._alias_location or last.location
                if start is None:
                    continue
                items = ", ".join(
                    item.name if item.alias is None else f"{item.name} as {item.alias}"
                    for item in statement.items
                )
                end = SourceLocation(
                    start.line,
                    start.column + len(last.alias or last.name),
                    start.filename,
                )
                return (
                    f" It is in {module}, which this file imports in part: "
                    f"import {module} ({items}, {name})",
                    (insert_fix(f"Import '{name}' too", [(end, f", {name}")]),),
                )
        return hint, (self._import_fix(module),)

    def _misspelled_statement(
        self, name: Identifier
    ) -> tuple[str, tuple[Fix, ...]] | None:
        """``brek``, ``esle`` and ``retrun(x)``: the undefined ``name`` starts a
        statement and is a slip of the keys for its keyword."""
        start = self._discarded_call
        while isinstance(start, BinaryOp | FunctionCall | IndexAccess):
            if isinstance(start, BinaryOp):
                start = start.left
            else:
                start = (
                    start.function if isinstance(start, FunctionCall) else start.target
                )
        if start is not name:
            return None
        best, sure = misspelled_keyword(name.name, _STATEMENT_KEYWORDS)
        if best is None or not sure:
            return None
        return (
            f" Did you mean the keyword '{best}'?",
            (replace_fix(name.location, name.name, best),),
        )

    def _import_fix(self, module: str) -> Fix:
        """The fix that adds ``import module``, which may be ``Module (name)``,
        below the other imports."""
        last = max((defn._end_line or 0 for defn in self._imports), default=0)
        return insert_fix(
            f"Add 'import {module}'",
            [(SourceLocation(last + 1, 1, ""), f"import {module}\n")],
        )

    def _kept_meaning(
        self,
        call: FunctionCall,
        name: str,
        receiver: Type,
        arguments: Sequence[CallArg],
        hint: str,
        fixes: tuple[Fix, ...],
    ) -> tuple[str, tuple[Fix, ...]]:
        """``hint`` and ``fixes`` for a call, without a fix that would change it.

        ``arguments`` follow the ``receiver`` it is called on. Where the result is not
        used, the other language's operation changes that value (`m.set(k, v)`)
        and Geno's returns a new one.
        """
        if name not in _FOREIGN_NAMES or not fixes:
            return hint, fixes
        changed = changed_result(name, arguments)
        if changed:
            return f"{hint} Note that {changed}", ()
        target = fixes[0].edits[0].text
        method = self._method_target(target, receiver)
        scope = self._builtin_env if method and method.builtin else self.global_env
        function = scope.lookup(method.name) if method is not None else None
        in_place = isinstance(function, FuncType) and isinstance(
            function.return_type, UnitType
        )
        if call is self._discarded_call and not in_place:
            return (
                f"{hint} It returns a new value and changes nothing: keep the "
                f"result, as in x = x.{target}(...)",
                (),
            )
        return hint, fixes

    def _record_captured_binding(
        self, name: str, env: TypeEnv, *, require_mutable: bool = False
    ) -> None:
        """Constrain future locals inserted into a closure's live parent frames."""
        binding_scope = env.binding_scope(name)
        if binding_scope is None:
            return
        intermediate_scopes = self._capture_path(binding_scope)
        if intermediate_scopes is None:
            # A parameter or local inside the lambda, not a captured binding.
            return
        type_ = binding_scope.bindings[name]
        if require_mutable:
            for captured_scope in [*intermediate_scopes, binding_scope]:
                captured_scope.captured_mutations.add(name)
        for intermediate in intermediate_scopes:
            intermediate.captured_types.setdefault(name, type_)
            if binding_scope is self.global_env and isinstance(type_, FuncType):
                # Global callables carry names/defaults and builtin/trait
                # dispatch metadata absent from FuncType. Preserving only the
                # structural type cannot make a later first shadow safe.
                intermediate.captured_global_calls.add(name)

    def _capture_path(self, binding_scope: TypeEnv) -> list[TypeEnv] | None:
        """The live scopes the innermost lambda reaches *binding_scope* through.

        The walk goes up from the lambda's capture environment. None means the
        binding is not captured: no lambda is being checked, or the binding
        lives inside the lambda, below its capture environment.
        """
        if self._lambda_capture_env is None:
            return None
        intermediate_scopes: list[TypeEnv] = []
        scope: TypeEnv | None = self._lambda_capture_env
        while scope is not None and scope is not binding_scope:
            intermediate_scopes.append(scope)
            scope = scope.parent
        if scope is None:
            return None
        return intermediate_scopes

    def _identifier_resolves_to_builtin(self, name: str, env: TypeEnv) -> bool:
        """Return True when an identifier still refers to a builtin function."""
        if env is self._builtin_env:
            return name in env.bindings
        if name not in self.builtin_types or name in self._user_defined_names:
            return False

        scope: TypeEnv | None = env
        while scope is not None and scope is not self.global_env:
            if name in scope.bindings:
                return False
            scope = scope.parent

        return name in self.global_env.bindings

    def _check_type_identifier(self, expr: TypeIdentifier, env: TypeEnv) -> Type:
        """Type check a type identifier (constructor with no args or module ref)."""
        # Before a `.`, an imported module's name is that module, even when a
        # nullary constructor, which has no fields, shares the name.
        if (
            expr.name in self._module_exports
            and self._member_read_from(expr) is not None
        ):
            return ModuleType(expr.name)

        # Check if it's a nullary constructor (O(1) lookup via reverse index)
        ctor_name = expr.name
        bound = self._constructors.get(ctor_name)
        if bound is not None:
            type_info = bound.owner
            type_name = type_info.name
            if bound.name != ctor_name:
                expr._resolved_constructor = bound.name
            fields = type_info.variants[bound.name]
            expr._constructor_scope = type_info.json_constructor_scope
            if len(fields) == 0:
                # Return the parent type (e.g., Option for None). For a
                # generic ADT, emit a fresh TypeVar per parameter so later
                # unification at a call/assignment site can bind them —
                # using AnyType here would silently unify with any
                # instantiation.
                if type_info.type_params:
                    return UserType(
                        type_name,
                        tuple(self._fresh_type_var(p) for p in type_info.type_params),
                        type_info.json_constructor_scope,
                    )
                return UserType(
                    type_name, definition_scope=type_info.json_constructor_scope
                )

        if expr.name in self._module_exports:
            self._error(
                self._module_value_message(expr.name, bound is not None),
                expr.location,
            )
            return _ANY_TYPE

        if self._is_lost(expr.name) and expr.name not in ("True", "False"):
            return _ANY_TYPE
        if expr.name in ("True", "False"):
            lowercase = expr.name.lower()
            self._error(
                f"Booleans are lowercase in Geno: write '{lowercase}'",
                expr.location,
                ErrorCode.TYPE_UNDEFINED_VAR,
                (replace_fix(expr.location, expr.name, lowercase),),
            )
            return BoolType()
        if (
            expr.name in _stdlib_module_names()
            and expr.location is not None
            and self._member_read_from(expr) is not None
        ):
            # `Math.sqrt(x)` without `import Math`.
            self._error(
                f"Unknown constructor: {expr.name}. {expr.name} is a standard "
                f"module: add 'import {expr.name}' at the top of the file",
                expr.location,
                ErrorCode.TYPE_MISMATCH,
                (self._import_fix(expr.name),),
            )
            return _ANY_TYPE
        if bound is not None:
            fields = bound.owner.variants[bound.name]
            names = ", ".join(field_name for field_name, _ in fields)
            self._error(
                f"Constructor {expr.name} takes {_count_noun(len(fields), 'argument')} "
                f"and is not a function value: write {expr.name}(...), or "
                f"fn({names}) -> {expr.name}({names}) where a function is expected",
                expr.location,
            )
            return _ANY_TYPE
        hint, fixes = self._missing_import_hint(expr.name, constructor=True)
        member = self._member_read_from(expr)
        if (
            member is not None
            and expr.name in self._import_summaries
            and expr.name not in self._imported_module_names
        ):
            # `A.g` with only `import A (f)`, which binds `f` and not `A`.
            hint = f" To write {expr.name}.{member}, add 'import {expr.name}'"
            fixes = (self._import_fix(expr.name),)
        if not hint:
            hint, fixes = _rename_fixes(
                expr.name, self._all_constructors(), expr.location
            )
        self._error(
            f"Unknown constructor: {expr.name}{'.' if hint else ''}{hint}",
            expr.location,
            ErrorCode.TYPE_MISMATCH,
            fixes,
        )
        return _ANY_TYPE

    def _module_value_message(self, name: str, is_constructor: bool) -> str:
        """What to report where the imported module *name* is used as a value."""
        ways = [
            f"name one of its functions, as in {name}.{symbol}"
            for symbol, type_ in self._module_exports[name].items()
            if isinstance(type_, FuncType)
            and type_.unavailable is None
            and symbol not in self._module_ambiguous_names[name]
            and not symbol[0].isupper()
        ][:1]
        if is_constructor:
            ways.append(f"call the constructor, as in {name}(...)")
        fix = ", or ".join(ways) or "use one of the names it exports"
        return f"'{name}' is a module, not a value: {fix}"

    def _check_list_literal(self, expr: ListLiteral, env: TypeEnv) -> Type:
        """Type check a list literal."""
        if not expr.elements:
            # Empty list: use a fresh TypeVar for the element so a later
            # unification (call-site or let/var with explicit annotation)
            # binds it. Using AnyType here would silently unify with any
            # element type and launder through generic identity calls.
            return ListType(self._fresh_type_var("elem"))

        elem_types = [self._check_expression(e, env) for e in expr.elements]
        if any(isinstance(t, NeverType) for t in elem_types):
            return NeverType()

        # Widen to the element type every other element is compatible with,
        # rather than anchoring on the first.  Int widens to Float but not the
        # reverse, so anchoring made inference order-dependent: `[2.5, 1, 3]`
        # inferred List[Float] while `[1, 2.5, 3]` -- the same list -- was
        # rejected with "expected Int, got Float", even under an explicit
        # `List[Float]` annotation, because the error was raised during
        # inference before the annotation was consulted.
        elem_type = self._join_literal_types(expr.elements, elem_types)

        mismatches = []
        for i, t in enumerate(elem_types):
            if not self._fits_literal(expr.elements[i], elem_type):
                mismatches.append(
                    self._error(
                        f"List element type mismatch: {_mismatch(elem_type, t)}"
                        + self._lambda_effect_cause(
                            elem_type, t, expr.elements[i], env
                        ),
                        expr.elements[i].location,
                    )
                )

        # An Int literal in a Float list must reach the backends as a Float,
        # exactly as it does under an explicit annotation, or an inferred
        # List[Float] would render as `[1, 2.5, 3]` instead of
        # `[1.0, 2.5, 3.0]`.  Recording the settled element type on every
        # element (rather than only the Float ones) also covers nesting --
        # `[[1], [2.5]]` -- because `_record_expected_runtime_type` recurses
        # through list literals.  Every consumer of the annotation gates on
        # `_expected_runtime_type_is_float`, so recording a non-Float type is
        # inert.
        for element in expr.elements:
            self._record_expected_runtime_type(element, elem_type)

        list_type = ListType(elem_type)
        return (
            self._as_expected(expr, list_type, mismatches) if mismatches else list_type
        )

    def _fits_literal(self, value: Expression, type_: Type) -> bool:
        """Whether *value* can be an element, a key or a value of type *type_*."""
        return self._types_compatible(type_, cast(Type, value._resolved_type))

    def _join_literal_types(
        self, values: Sequence[Expression], types: list[Type]
    ) -> Type:
        """The one type that *values*, which have *types*, have in a literal.

        The type every other element is compatible with wins, so Int widens
        to Float in any order. An element whose type still has an inference
        placeholder (``Leaf`` is ``Tree[_]``, ``None`` is ``Option[_]``,
        ``Err("x")`` is ``Result[_, String]``) is compatible with anything
        there, so the placeholders are then filled from the other elements,
        as match arms are: ``[Leaf, Node(Leaf, "s", Leaf)]`` is a
        ``List[Tree[String]]``, not a ``List[Tree[_]]`` that a
        ``List[Tree[Int]]`` annotation would accept. A type without type
        variables also wins over one that has some: ``[same, half]`` holds
        what ``half`` is, whichever comes first.

        Where no element's type is the common one, the types are joined part
        by part, as those of branches are: ``[(0, 0.5), (1.5, 2)]`` is a
        ``List[(Float, Float)]``.
        """
        chosen = self._literal_type_of(types)
        if all(self._types_compatible(chosen, type_) for type_ in types):
            return chosen
        joined: Type | None = types[0]
        for type_ in types[1:]:
            joined = joined and self._joined(joined, type_)
        if joined is None or not all(self._fits(value, joined) for value in values):
            return chosen
        for value in values:
            self._retype(value, joined)
        return joined

    def _literal_type_of(self, types: list[Type]) -> Type:
        """The one of *types* that the others are compatible with, if any is."""
        chosen = types[0]
        for candidate in types[1:]:
            narrows = self._has_type_vars(chosen) and not self._has_type_vars(candidate)
            if not narrows and self._types_compatible(chosen, candidate):
                continue
            instantiated = self._instantiated_beside(chosen, candidate)
            if instantiated is not None:
                chosen = instantiated
            elif self._types_compatible(candidate, chosen):
                chosen = candidate
        if not any(self._placeholder_identity_mapping(t) for t in types):
            return chosen

        def concrete_common(left: Type, right: Type) -> Type | None:
            if self._has_type_vars(left) or self._has_type_vars(right):
                return None
            return self._common_arm_type(left, right)

        for candidate in types:
            filled = _fill_fresh_placeholders(chosen, candidate, concrete_common)
            if filled is not None:
                chosen = filled
        return chosen

    def _check_map_literal(self, expr: MapLiteral, env: TypeEnv) -> Type:
        """Type check `{key: value, ...}`: one key type, one value type."""
        if not expr.entries:
            return MapType(self._fresh_type_var("key"), self._fresh_type_var("value"))
        key_types = [self._check_expression(e.key, env) for e in expr.entries]
        value_types = [self._check_expression(e.value, env) for e in expr.entries]
        if any(isinstance(t, NeverType) for t in key_types + value_types):
            return NeverType()

        # As for list elements: widen Int to Float in any order, and fill
        # inference placeholders from the other entries.
        keys = [entry.key for entry in expr.entries]
        values = [entry.value for entry in expr.entries]
        key_type = self._join_literal_types(keys, key_types)
        value_type = self._join_literal_types(values, value_types)
        seen_keys: set[object] = set()
        mismatches = []
        for entry, k_type, v_type in zip(expr.entries, key_types, value_types):
            if not self._fits_literal(entry.key, key_type):
                mismatches.append(
                    self._error(
                        f"Map key type mismatch: {_mismatch(key_type, k_type)}",
                        entry.key.location,
                    )
                )
            if not self._fits_literal(entry.value, value_type):
                mismatches.append(
                    self._error(
                        f"Map value type mismatch: {_mismatch(value_type, v_type)}"
                        + self._lambda_effect_cause(
                            value_type, v_type, entry.value, env
                        ),
                        entry.value.location,
                    )
                )
            literal = _literal_key(entry.key)
            if literal is not None:
                if literal in seen_keys:
                    self._error(
                        f"Duplicate key {_render_literal_key(literal)} in map literal",
                        entry.key.location,
                    )
                seen_keys.add(literal)
            self._record_expected_runtime_type(entry.key, key_type)
            self._record_expected_runtime_type(entry.value, value_type)
        self._validate_hashable_key_type("Map", "key", key_type, expr.location)
        map_type_ = MapType(key_type, value_type)
        return (
            self._as_expected(expr, map_type_, mismatches) if mismatches else map_type_
        )

    def _check_membership(
        self, expr: BinaryOp, element_type: Type, container_type: Type
    ) -> Type:
        """``x in c``: an element of a list or set, a substring, or a map key.

        Records the builtin that tests it, which every backend calls.
        """
        if isinstance(container_type, AnyType) or isinstance(element_type, AnyType):
            return _BOOL_TYPE
        if isinstance(container_type, NeverType):
            container_type = ListType(element_type)
        member: tuple[str, Type] | None = None
        if isinstance(container_type, ListType):
            member = ("contains", container_type.element_type)
        elif isinstance(container_type, SetType):
            member = ("set_contains", container_type.element_type)
        elif isinstance(container_type, StringType):
            member = ("string_contains", _STRING_TYPE)
        elif isinstance(container_type, MapType):
            member = ("map_contains_key", container_type.key_type)
        elif isinstance(container_type, MutableMapType):
            member = ("mutable_map_contains", container_type.key_type)
        if member is None:
            self._error(
                f"Cannot test membership in {container_type}: "
                "'in' tests an element of a List or Set, a substring of a "
                "String, or a key of a Map",
                expr.location,
            )
            return _BOOL_TYPE
        builtin, member_type = member
        if not self._types_compatible(member_type, element_type):
            self._error(
                f"'in' on {container_type} "
                + _mismatch(member_type, element_type, "needs {}, got {}"),
                expr.location,
            )
        elif builtin != "contains" and self._has_type_vars(member_type):
            # An empty literal takes the tested value's type.
            collection, role = (
                ("Set", "element") if builtin == "set_contains" else ("Map", "key")
            )
            self._validate_hashable_key_type(
                collection, role, element_type, expr.location
            )
        expr._resolved_builtin_name = builtin
        return _BOOL_TYPE

    def _concatenated_list_type(
        self, expr: BinaryOp, left: ListType, right: ListType
    ) -> Type:
        """``xs + ys`` concatenates two lists of one element type.

        `[] + xs` takes the other list's type, and a `List[Int]` joins a
        `List[Float]` as Floats, as it would be passed to one.
        """
        result: Type
        if self._has_type_vars(left.element_type):
            result = right
        elif self._types_compatible(left, right):
            result = left
        elif self._types_compatible(right, left):
            result = right
        else:
            self._error(
                _mismatch(
                    left,
                    right,
                    "Cannot concatenate {} and {}: both lists need the same element type",
                ),
                expr.location,
            )
            return left
        self._record_expected_runtime_type(expr.left, result)
        self._record_expected_runtime_type(expr.right, result)
        expr._resolved_builtin_name = "concat"
        return result

    def _check_format_spec(self, expr: BinaryOp, env: TypeEnv) -> Type:
        """``{value:spec}`` in an f-string: the spec must fit the value's type.

        Records how the runtime formats the value: as an Int, as a Float, or
        as text. For text the value becomes its own one-part f-string, so the
        backends pad exactly what the f-string would have written.
        """
        value_type = self._check_expression(expr.left, env)
        spec_text = cast(StringLiteral, expr.right).value
        if isinstance(value_type, IntType):
            static_kind = "int"
        elif isinstance(value_type, FloatType):
            static_kind = "float"
        else:
            static_kind = "text"
        try:
            spec = parse_format_spec(spec_text)
            kind = value_kind(spec, static_kind, spec_text)
        except FormatSpecError as error:
            if not isinstance(value_type, AnyType):
                self._error(str(error), expr.right.location, ErrorCode.TYPE_FORMAT_SPEC)
            return _STRING_TYPE
        expr._resolved_builtin_name = kind
        if kind == "text" and static_kind in ("int", "float") and not spec.align:
            # A number is right-aligned unless the spec says otherwise, also
            # when it is padded as the text `to_string` writes (an Int under
            # `s`, a Float without a type).
            cast(StringLiteral, expr.right).value = ">" + spec_text
        if (
            kind == "text"
            and not isinstance(value_type, StringType)
            and not isinstance(expr.left, FStringExpr)
        ):
            expr.left = FStringExpr(location=expr.left.location, parts=[expr.left])
        return _STRING_TYPE

    def _check_slice(self, expr: BinaryOp, env: TypeEnv) -> Type:
        """``xs[a:b]``: part of a List or a String, with Int bounds.

        A bound may be left out or negative, and one past either end is
        clamped, so a slice never fails at run time.
        """
        target_type = self._check_expression(expr.left, env)
        for name, bound in zip(("start", "stop"), slice_bounds(expr)):
            if bound is None:
                continue
            bound_type = self._check_expression(bound, env)
            if not isinstance(bound_type, (IntType, AnyType, NeverType)):
                self._error(
                    f"Slice {name} must be Int, got {bound_type}",
                    bound.location,
                )
        if isinstance(target_type, (ListType, StringType, BytesType, AnyType)):
            return target_type
        self._error(
            f"Cannot slice {target_type}: a slice takes part of "
            "a List, a String, or Bytes",
            expr.location,
        )
        return _ANY_TYPE

    def _report_unknown_fields(
        self,
        owner: ConstructorCall | ConstructorPattern,
        written: Iterable[tuple[str | None, SourceLocation | None]],
        declared: Sequence[str],
        code: ErrorCode,
    ) -> bool:
        """Report each ``written`` field that the constructor does not have."""
        written = list(written)
        names = {name for name, _location in written}
        unknown = [
            (name, location)
            for name, location in written
            if name is not None and name not in declared
        ]
        for name, location in unknown:
            hint, fixes = _rename_fixes(
                name,
                [field for field in declared if field not in names],
                location,
                operation=False,
            )
            self._error(
                f"Constructor {owner.constructor} has no field '{name}'; its "
                f"fields are: {', '.join(declared) or 'none'}"
                f"{'.' + hint if fixes else ''}",
                location or owner.location,
                code,
                fixes,
            )
        return bool(unknown)

    def _order_named_fields(
        self, pattern: ConstructorPattern, declared: list[str]
    ) -> bool:
        """Rewrite ``Cfg(port: p, ..)`` to the positional pattern it means.

        Each declared field takes the subpattern written for it, or ``_``
        when ``..`` left it out. The names are then cleared, so exhaustiveness
        and every backend see an ordinary constructor pattern. Returns False,
        after reporting why, when the names do not fit the constructor.
        """
        assert pattern.field_names is not None
        written = dict(zip(pattern.field_names, pattern.subpatterns))
        if self._report_unknown_fields(
            pattern,
            zip_longest(pattern.field_names, pattern._field_name_locations),
            declared,
            ErrorCode.TYPE_PATTERN_MISMATCH,
        ):
            return False
        missing = [name for name in declared if name not in written]
        if missing and not pattern.ignores_rest:
            self._error(
                f"This {pattern.constructor} pattern leaves out "
                f"{', '.join(missing)}; name each field or end the pattern "
                "with '..' to ignore the rest",
                pattern.location,
                ErrorCode.TYPE_PATTERN_MISMATCH,
            )
            return False
        pattern.subpatterns = [
            written.get(name) or WildcardPattern(location=pattern.location)
            for name in declared
        ]
        pattern.field_names = None
        pattern.ignores_rest = False
        return True

    def _check_binary_op(self, expr: BinaryOp, env: TypeEnv) -> Type:
        """Type check a binary operation."""
        if expr.operator == SLICE_OPERATOR:
            return self._check_slice(expr, env)
        if expr.operator == FORMAT_OPERATOR:
            return self._check_format_spec(expr, env)
        if expr.operator == "+" and isinstance(expr._context_type, ListType):
            expr.left._context_type = expr.right._context_type = expr._context_type
        left_type = self._check_expression(expr.left, env)
        right_type = self._check_expression(expr.right, env)
        if isinstance(left_type, AsyncType) != isinstance(right_type, AsyncType) or (
            isinstance(left_type, AsyncType) and expr.operator not in ("==", "!=")
        ):
            left_type = self._await_result(expr.left, left_type)
            right_type = self._await_result(expr.right, right_type)

        if expr.operator == "in":
            return self._check_membership(expr, left_type, right_type)

        # An operand that already failed to check was reported where it failed.
        if expr.operator in _NUMERIC_OPERATORS and (
            isinstance(left_type, AnyType) or isinstance(right_type, AnyType)
        ):
            return _ANY_TYPE

        # Never fits wherever a value is expected (spec 7.14), so an operand
        # that never yields one has whatever type the other operand needs.
        if expr.operator not in ("and", "or"):
            if isinstance(left_type, NeverType):
                left_type = right_type
            elif isinstance(right_type, NeverType):
                right_type = left_type
            if isinstance(left_type, NeverType):
                return _BOOL_TYPE if expr.operator in _COMPARISONS else left_type

        # Bitwise operators (Int only)
        if expr.operator in ("&", "^", "<<", ">>"):
            if not self._usable_as(left_type, IntType):
                self._error(
                    f"Left operand of '{expr.operator}' must be Int, got {left_type}",
                    expr.location,
                )
            if not self._usable_as(right_type, IntType):
                self._error(
                    f"Right operand of '{expr.operator}' must be Int, got {right_type}",
                    expr.location,
                )
            return _INT_TYPE

        # Exponentiation
        if expr.operator == "**":
            if isinstance(left_type, IntType) and isinstance(right_type, IntType):
                return _INT_TYPE
            elif isinstance(left_type, (IntType, FloatType)) and isinstance(
                right_type, (IntType, FloatType)
            ):
                return _FLOAT_TYPE
            else:
                self._error(
                    f"Cannot apply '**' to {left_type} and {right_type}: "
                    f"both operands must be numeric (Int or Float)",
                    expr.location,
                )
                return _ANY_TYPE

        # Arithmetic operators
        if expr.operator in ("+", "-", "*", "/", "%"):
            if (
                expr.operator == "+"
                and isinstance(left_type, StringType)
                and isinstance(right_type, StringType)
            ):
                return _STRING_TYPE
            if (
                expr.operator == "+"
                and isinstance(left_type, BytesType)
                and isinstance(right_type, BytesType)
            ):
                return _BYTES_TYPE
            if (
                expr.operator == "+"
                and isinstance(left_type, ListType)
                and isinstance(right_type, ListType)
            ):
                return self._concatenated_list_type(expr, left_type, right_type)
            if isinstance(left_type, IntType) and isinstance(right_type, IntType):
                return _INT_TYPE
            elif (
                isinstance(left_type, FloatType) and isinstance(right_type, FloatType)
            ) or (
                isinstance(left_type, (IntType, FloatType))
                and isinstance(right_type, (IntType, FloatType))
            ):
                return _FLOAT_TYPE
            elif (
                num_result := self._num_param_arithmetic(left_type, right_type)
            ) is not None:
                return num_result
            else:
                repeated = _repetition_hint(left_type, right_type)
                if expr.operator == "*" and repeated:
                    self._error(
                        f"Cannot apply '*' to {left_type} and {right_type}{repeated}",
                        expr.location,
                        fixes=expr._repetition_fix,
                    )
                    return _ANY_TYPE
                hint = _numeric_bound_hint(left_type, right_type)
                if expr.operator == "+" and (
                    isinstance(left_type, StringType)
                    or isinstance(right_type, StringType)
                ):
                    # `"total: " + n` (JavaScript, Java): Geno converts explicitly.
                    hint = (
                        ". Convert the other value with to_string(...), or write "
                        'an f-string, as in f"total: {n}"'
                    )
                elif isinstance(left_type, (OptionType, ResultType)) or isinstance(
                    right_type, (OptionType, ResultType)
                ):
                    # `parse_int(s) + 1`, `m.get(k) + 1`, `xs.find(p) + 1`.
                    wrapper = (
                        left_type
                        if isinstance(left_type, (OptionType, ResultType))
                        else right_type
                    )
                    missing = "None" if isinstance(wrapper, OptionType) else "an Err"
                    hint = (
                        f". The {wrapper} may be {missing}: take its "
                        "value first, with value.unwrap_or(default) or a match"
                    )
                self._error(
                    f"Cannot apply '{expr.operator}' to {left_type} and {right_type}: "
                    f"both operands must be numeric (Int or Float)"
                    f"{' or both String for concatenation' if expr.operator == '+' else ''}"
                    f"{hint}",
                    expr.location,
                )
                return _ANY_TYPE

        # Equality operators
        if expr.operator in ("==", "!="):
            if not (
                self._types_compatible(left_type, right_type)
                or self._types_compatible(right_type, left_type)
            ):
                self._error(
                    _mismatch(left_type, right_type, "Cannot compare {} with {}")
                    + self._comparison_hint(left_type, right_type),
                    expr.location,
                )
            return _BOOL_TYPE

        # Ordering operators
        if expr.operator in ("<", ">", "<=", ">="):
            if not self._types_orderable(left_type, right_type):
                hint = _ordering_bound_hint(left_type, right_type)
                self._error(
                    f"Cannot apply '{expr.operator}' to {left_type} and {right_type}: "
                    f"operands must both be numeric (Int or Float) or both String"
                    f"{hint}",
                    expr.location,
                )
            return _BOOL_TYPE

        # Logical operators
        if expr.operator in ("and", "or"):
            if not self._usable_as(left_type, BoolType):
                self._error(
                    f"Left operand of '{expr.operator}' must be Bool, got {left_type}",
                    expr.location,
                )
            if not self._usable_as(right_type, BoolType):
                self._error(
                    f"Right operand of '{expr.operator}' must be Bool, got {right_type}",
                    expr.location,
                )
            return _BOOL_TYPE

        self._error(f"Unknown operator: {expr.operator}", expr.location)
        return _ANY_TYPE

    def _types_orderable(self, left_type: Type, right_type: Type) -> bool:
        """Return whether the pair supports Geno ordering operators."""
        if isinstance(left_type, AnyType) or isinstance(right_type, AnyType):
            return True
        if _is_numeric(left_type) and _is_numeric(right_type):
            # A `Num` type parameter is an Int or a Float, so it compares
            # with any number.
            return True
        if isinstance(left_type, TypeParam) and left_type == right_type:
            return left_type.has_bound("Ord")
        return (
            isinstance(left_type, StringType) and isinstance(right_type, StringType)
        ) or (isinstance(left_type, BytesType) and isinstance(right_type, BytesType))

    @staticmethod
    def _num_param_arithmetic(left_type: Type, right_type: Type) -> Type | None:
        """Result type of arithmetic involving a `Num` type parameter.

        ``T op T``, ``T op Int`` and ``Int op T`` are ``T``: for either
        instantiation, Int or Float, the operation yields that same type. With
        a Float operand the result is Float whatever ``T`` is.
        """
        param = next(
            (
                t
                for t in (left_type, right_type)
                if isinstance(t, TypeParam) and t.has_bound("Num")
            ),
            None,
        )
        if param is None:
            return None
        other = right_type if param is left_type else left_type
        if other == param or isinstance(other, IntType):
            return param
        if isinstance(other, FloatType):
            return _FLOAT_TYPE
        return None

    def _check_unary_op(self, expr: UnaryOp, env: TypeEnv) -> Type:
        """Type check a unary operation."""
        operand_type = self._check_expression(expr.operand, env)
        operand_type = self._await_result(expr.operand, operand_type)

        if expr.operator == "-":
            if isinstance(operand_type, IntType):
                return _INT_TYPE
            elif isinstance(operand_type, FloatType):
                return _FLOAT_TYPE
            elif (
                isinstance(operand_type, NeverType)
                or self._already_reported(operand_type)
                or (
                    isinstance(operand_type, TypeParam)
                    and operand_type.has_bound("Num")
                )
            ):
                return operand_type
            elif expr._decrement is not None:
                message, location, fixes = expr._decrement
                self._error(
                    f"{message}. Read as '- -', it negates what follows, "
                    f"which has type {operand_type}",
                    location,
                    fixes=fixes,
                )
                return _ANY_TYPE
            else:
                self._error(
                    f"Cannot negate type {operand_type}: "
                    f"the '-' operator requires Int or Float",
                    expr.location,
                )
                return _ANY_TYPE

        if expr.operator == "not":
            if not self._usable_as(operand_type, BoolType):
                self._error(f"'not' requires Bool, got {operand_type}", expr.location)
            return _BOOL_TYPE

        if expr.operator == "~":
            if not self._usable_as(operand_type, IntType):
                self._error(f"'~' requires Int, got {operand_type}", expr.location)
            return _INT_TYPE

        self._error(f"Unknown unary operator: {expr.operator}", expr.location)
        return _ANY_TYPE

    def _check_function_call(self, expr: FunctionCall, env: TypeEnv) -> Type:
        """Type check a function call."""
        outer = self._known_receiver
        try:
            return self._check_call(expr, env)
        finally:
            self._known_receiver = outer

    def _check_receiver(self, receiver: Expression, env: TypeEnv) -> Type:
        """Check the first argument of the call being checked.

        What the call means can depend on its type. The argument is not checked
        again with the others: in a chain of calls that would take exponential
        time.
        """
        type_ = self._check_expression(receiver, env)
        self._known_receiver = (receiver, env)
        return type_

    def _check_call(self, expr: FunctionCall, env: TypeEnv) -> Type:
        if expr._type_argument is not None and isinstance(expr.function, IndexAccess):
            indexed_name = cast(Identifier, expr.function.target)
            if self._identifier_resolves_to_builtin(
                indexed_name.name, env
            ) or isinstance(env.lookup(indexed_name.name), FuncType):
                # A function binding cannot be indexed. Shadowing functions
                # receive the diagnostic for unsupported type arguments below.
                expr.function = indexed_name
        expr._generic_call = None
        if isinstance(expr.function, FieldAccess):
            method = self._resolve_method_call(expr, env)
            if method is not None:
                return method
        func_expr = expr.function
        func_expr_type = type(func_expr)
        identifier_func = (
            cast(Identifier, func_expr) if func_expr_type is Identifier else None
        )
        arguments = expr.arguments
        callee_env = self._name_env(func_expr, env)
        # Type checking and effect inference resolve the same lexical receiver.
        trait_call = self._resolve_trait_call(expr, env)
        builtin_name = None
        if (
            identifier_func is not None
            and trait_call is None
            and self._identifier_resolves_to_builtin(identifier_func.name, callee_env)
        ):
            builtin_name = identifier_func.name
            expr._resolved_builtin_name = builtin_name
            if callee_env is env:
                self._record_captured_binding(identifier_func.name, env)
            if builtin_name in MUTATED_ARGUMENTS:
                self._classify_builtin_write(expr, mutated_argument(expr), env)

        if builtin_name in TYPED_JSON_BUILTINS:
            assert identifier_func is not None
            return self._check_typed_json_call(expr, builtin_name, identifier_func, env)
        if identifier_func is not None and expr._type_argument is not None:
            # The parser reads `json_decode[T](...)` by name; here the name is
            # the program's own, which takes no type argument.
            self._error(
                f"'{identifier_func.name}' here is not the builtin json_decode, "
                "so it takes no type in brackets; remove the brackets, or "
                "rename the definition that hides the builtin",
                expr.location,
                ErrorCode.TYPE_JSON_FORM,
            )

        # Special case: range accepts 1 to 3 arguments; `range(n)` is `range(0, n)`
        if builtin_name == "range" and len(arguments) in (1, 2, 3):
            if any(arg.name is not None for arg in arguments):
                self._validate_special_builtin_named_args(
                    arguments,
                    ["end"] if len(arguments) == 1 else ["start", "end"],
                    expr.location,
                )
            for arg in arguments:
                arg_type = self._check_expression(arg.value, env)
                arg_type = self._await_result(arg.value, arg_type, alone=True)
                if not self._usable_as(arg_type, IntType):
                    self._error(
                        f"range expects Int arguments, got {arg_type}",
                        arg.value.location,
                    )
            return ListType(_INT_TYPE)

        if builtin_name == "length" and len(arguments) == 1:
            self._validate_special_builtin_named_args(
                arguments, ["list"], expr.location
            )
            arg_type = self._check_receiver(arguments[0].value, env)
            arg_type = self._await_result(arguments[0].value, arg_type, alone=True)
            if not isinstance(
                arg_type, (ListType, StringType, BytesType, ArrayType, NeverType)
            ):
                target = self._overload_target(expr, arg_type, env)
                if target is not None:
                    return self._check_overloaded_call(expr, target, env)
                if not self._already_reported(arg_type):
                    self._error(
                        f"Argument 1 type mismatch: expected List[T], String, Bytes, or Array[T], got {arg_type}",
                        arguments[0].value.location,
                    )
            return _INT_TYPE

        if builtin_name == "sort" and len(arguments) == 1:
            # The comparator is optional: `xs.sort()` uses the natural order
            # `sort_by` orders keys by (proposal 0010).
            self._validate_special_builtin_named_args(
                arguments, ["list"], expr.location
            )
            arg_type = self._check_receiver(arguments[0].value, env)
            arg_type = self._await_result(arguments[0].value, arg_type, alone=True)
            if isinstance(arg_type, (ListType, NeverType)):
                return arg_type
            target = self._overload_target(expr, arg_type, env)
            if target is not None:
                return self._check_overloaded_call(expr, target, env)
            if not isinstance(arg_type, AnyType):
                self._error(
                    f"Argument 1 type mismatch: expected List[T], got {arg_type}",
                    arguments[0].value.location,
                )
            return ListType(_ANY_TYPE)

        if trait_call is not None:
            impl_func_type, trait_param_names, ordered_trait_args = trait_call
            assert identifier_func is not None
            method_name = identifier_func.name
            # As for any call, the receiver of a method call is not counted.
            receiver = 1 if expr._method_call is not None else 0
            positional_count = sum(
                1 for arg in arguments[receiver:] if arg.name is None
            )
            most = len(impl_func_type.param_types)
            least = most - self._call_parameter_info(identifier_func, env).default_count
            written = max(len(arguments), least) - receiver
            if written >= 3 and positional_count > 0 and not _is_stage_call(expr):
                self._error(
                    f"Function '{method_name}' has {len(impl_func_type.param_types)} parameters; use named arguments for clarity (e.g., param_name: value)",
                    expr.location,
                )

            if not least <= len(arguments) <= most:
                self._error(
                    f"'{method_name}' expects "
                    + (
                        _count_noun(most, "argument")
                        if least == most
                        else f"{least} to {most} arguments"
                    )
                    + f", but {len(arguments)} "
                    f"{'was' if len(arguments) == 1 else 'were'} given",
                    expr.location,
                    ErrorCode.TYPE_WRONG_ARITY,
                )
            for i, expected_type in enumerate(impl_func_type.param_types):
                call_arg = ordered_trait_args[i]
                if call_arg is None and i >= least:
                    continue
                if call_arg is None:
                    self._error(
                        f"Missing argument for parameter '{trait_param_names[i]}'",
                        expr.location,
                        ErrorCode.TYPE_WRONG_ARITY,
                    )
                    continue
                arg_type = self._check_as(call_arg.value, expected_type, env)
                self._record_expected_runtime_type(call_arg.value, expected_type)
                if not self._types_compatible(expected_type, arg_type):
                    self._error(
                        f"Argument {i + 1} type mismatch: {_mismatch(expected_type, arg_type)}"
                        + self._lambda_effect_cause(
                            expected_type, arg_type, call_arg.value, env
                        ),
                        call_arg.value.location,
                    )
            return impl_func_type.return_type

        if identifier_func is not None and self._reject_ambiguous_import_use(
            identifier_func.name, callee_env, expr.location
        ):
            return _ANY_TYPE

        if (
            identifier_func is not None
            and callee_env.lookup(identifier_func.name) is None
            and identifier_func.name not in self._target_rejected
        ):
            if identifier_func is self._stage_checked:
                # Say what a stage without named arguments is told.
                return self._check_expression(func_expr, env)
            name = identifier_func.name
            errors_before = len(self.errors)
            argument_types = self._argument_types(arguments, env)
            if self._is_lost(name):
                return _ANY_TYPE
            argument_errors = self.errors[errors_before:]
            del self.errors[errors_before:]
            hint, fixes = self._undefined_call_hint(
                expr, identifier_func, argument_types, env
            )
            if not fixes:
                keyword = self._misspelled_statement(identifier_func)
                hint, fixes = keyword or (hint, fixes)
            # Every hint form is a sentence of its own, so the name needs a
            # stop before it: without one the two run together as
            # "Undefined function: char_at Did you forget to 'import String'?".
            # Only when a hint follows — a bare message keeps house style.
            self._error(
                f"Undefined function: {name}{'.' if hint else ''}{hint}",
                expr.location,
                ErrorCode.TYPE_UNDEFINED_FUNC,
                fixes,
            )
            self.errors.extend(argument_errors)
            return _ANY_TYPE

        func_type = self._check_expression(func_expr, env)
        if (
            identifier_func is not None
            and not isinstance(func_type, FuncType)
            and self._undeclared_type(identifier_func.name) is not None
        ):
            # A call of the function whose name was assigned (`sum = 1`).
            func_type = _ANY_TYPE

        if self._already_reported(func_type):
            for argument in arguments:
                # The unknown function would say what a lambda is given.
                if not self._needs_context(argument.value, env):
                    self._check_expression(argument.value, env)
            return _ANY_TYPE

        if not isinstance(func_type, FuncType):
            self._error(
                f"Cannot call non-function type: {func_type}",
                expr.location,
                ErrorCode.TYPE_NOT_CALLABLE,
            )
            return _ANY_TYPE

        # Check argument count (with default parameter support)
        call_param_info = self._call_parameter_info(func_expr, callee_env)
        func_name_for_defaults = call_param_info.default_lookup_name
        num_defaults = call_param_info.default_count
        min_args = len(func_type.param_types) - num_defaults
        max_args = len(func_type.param_types)

        if (
            not (min_args <= len(arguments) <= max_args)
            and arguments
            and not self._needs_context(arguments[0].value, env)
        ):
            # `max(xs)`: a call the named function rejects by its argument
            # count may still be the method call it spells (`xs.max()`).
            first_type = self._check_receiver(arguments[0].value, env)
            target = self._overload_target(expr, first_type, env)
            if target is not None:
                return self._check_overloaded_call(expr, target, env)
        if not (min_args <= len(arguments) <= max_args):
            callee_desc = (
                f"'{func_name_for_defaults}'" if func_name_for_defaults else "function"
            )
            given = len(arguments)
            if expr._method_call is not None:
                # The receiver is written before the dot: count what follows.
                callee_desc = f"Method '{expr._method_call}'"
                min_args, max_args, given = min_args - 1, max_args - 1, given - 1
                after = " after the receiver"
            else:
                after = ""
            hint = ""
            if func_name_for_defaults == "print" and given > max_args:
                hint = (
                    ". print takes one value: build the text with an f-string, "
                    'as in print(f"{a} {b}")'
                )
            if min_args == max_args:
                self._error(
                    f"{callee_desc} expects {_count_noun(max_args, 'argument')}"
                    f"{after}, but {given} {'was' if given == 1 else 'were'} "
                    f"given{hint}",
                    expr.location,
                    ErrorCode.TYPE_WRONG_ARITY,
                )
            else:
                self._error(
                    f"{callee_desc} expects {min_args} to {max_args} arguments"
                    f"{after}, but {given} {'was' if given == 1 else 'were'} "
                    f"given{hint}",
                    expr.location,
                    ErrorCode.TYPE_WRONG_ARITY,
                )

        # Get parameter names if available (for named argument support)
        param_names = list(call_param_info.param_names)

        # For LLM-friendliness: a call that writes, or must write, three or more
        # arguments names them. A method call's receiver is written before the
        # dot, so it is not one of them: `xs.fold(0, f)` stays positional. A
        # function value has no parameter names to write.
        receiver = 1 if expr._method_call is not None else 0
        required_param_count = max(len(arguments), min_args) - receiver
        if required_param_count >= 3 and param_names and not _is_stage_call(expr):
            positional_count = sum(
                1 for arg in arguments[receiver:] if arg.name is None
            )
            if positional_count > 0 and expr._method_call is not None:
                after_receiver = param_names[1:]
                rendered = ", ".join(f"{param}: ..." for param in after_receiver)
                self._error(
                    f"Method '{expr._method_call}' takes {len(after_receiver)} "
                    "arguments after the receiver; name them: "
                    f".{expr._method_call}({rendered})",
                    expr.location,
                    ErrorCode.TYPE_MISMATCH,
                    _name_arguments_fix(arguments[1:], after_receiver),
                )
            elif positional_count > 0:
                callee_display = call_param_info.callee_display
                self._error(
                    f"Function '{callee_display or 'function'}' has "
                    f"{len(func_type.param_types)} parameters; "
                    f"use named arguments for clarity"
                    f"{_named_argument_example(callee_display, param_names)}",
                    expr.location,
                    ErrorCode.TYPE_MISMATCH,
                    _name_arguments_fix(arguments, param_names),
                )

        # Handle named arguments by reordering to match parameter order
        has_named_args = any(arg.name for arg in arguments)

        # Named arguments are only supported for direct function calls (identifiers)
        # where we know the parameter names. For lambdas/function values, we can't
        # reliably determine parameter names at compile time.
        if has_named_args and not param_names:
            self._error(
                "Named arguments are only supported for direct function calls, "
                "not for lambda expressions or function values",
                expr.location,
            )

        # Determine whether we need TypeVar substitution tracking.
        # When the signature contains TypeVars, we collect bindings so that
        # e.g. append([1,2,3], "oops") is rejected (T bound to Int, then
        # String doesn't match).
        use_subs = self._has_type_vars(func_type)
        subs: dict[str, Type] = {}
        slots: Sequence[tuple[Expression | None, Type]] = ()
        mismatches: list[TypeError] = []
        has_never_arg = False
        # Parameters whose argument left a type open, as `set_from_list([])`
        # does: another argument can settle it on one that cannot be hashed.
        open_arguments: list[tuple[Type, SourceLocation]] = []

        if has_named_args and param_names:
            if (
                any(arg.name and arg.name not in param_names for arg in arguments)
                and arguments[0].name is None
                and not self._needs_context(arguments[0].value, env)
            ):
                # The names may be those of the method call this one spells.
                first_type = self._check_receiver(arguments[0].value, env)
                if not self._types_compatible(func_type.param_types[0], first_type):
                    target = self._overload_target(expr, first_type, env)
                    if target is not None:
                        return self._check_overloaded_call(expr, target, env)
            ordered_args = self._reorder_call_args(
                arguments, param_names, func_type.param_types, expr.location
            )
            for i in range(min_args):
                if ordered_args[i] is None:
                    self._error(
                        f"Missing argument for parameter '{param_names[i]}'",
                        expr.location,
                        ErrorCode.TYPE_WRONG_ARITY,
                    )
            named = list(zip(ordered_args, func_type.param_types))
            slots = [(arg.value if arg else None, type_) for arg, type_ in named]
            for i in self._arguments_in_order(
                slots, func_type.return_type, expr._context_type, subs, env
            ):
                maybe_arg, expected_type = named[i]
                self._remade = None
                if maybe_arg is not None:
                    ca = maybe_arg
                    arg_type = self._check_as(
                        ca.value, self._apply_substitutions(expected_type, subs), env
                    )
                    has_never_arg = has_never_arg or isinstance(arg_type, NeverType)
                    if self._has_type_vars(arg_type):
                        open_arguments.append((expected_type, ca.value.location))
                        arg_type = self._freshen_type_vars(
                            arg_type,
                            f"__arg{i}_",
                            self._placeholder_identity_mapping(arg_type),
                        )
                    accepted = (
                        self._types_compatible_with_subs(expected_type, arg_type, subs)
                        if use_subs
                        else self._types_compatible(expected_type, arg_type)
                    )
                    if i == 0:
                        target = self._first_argument_target(
                            expr, ca.value, arg_type, accepted, env
                        )
                        if target is not None:
                            return self._check_overloaded_call(expr, target, env)
                    if not accepted:
                        resolved = (
                            self._apply_substitutions(expected_type, subs)
                            if use_subs
                            else expected_type
                        )
                        mismatches.append(
                            self._error(
                                f"Argument '{param_names[i]}' type mismatch: {_mismatch(resolved, arg_type)}"
                                + self._lambda_effect_cause(
                                    resolved, arg_type, ca.value, env
                                )
                                + self._int_argument_hint(
                                    expected_type, arg_type, slots
                                ),
                                ca.value.location,
                            )
                        )
                    self._record_expected_runtime_type(
                        ca.value,
                        self._apply_substitutions(expected_type, subs),
                    )
        else:
            # Check argument types positionally.
            positional = list(zip(arguments, func_type.param_types))
            slots = [(arg.value, type_) for arg, type_ in positional]
            for i in self._arguments_in_order(
                slots, func_type.return_type, expr._context_type, subs, env
            ):
                arg, expected_type = positional[i]
                self._remade = None
                arg_type = self._check_as(
                    arg.value, self._apply_substitutions(expected_type, subs), env
                )
                has_never_arg = has_never_arg or isinstance(arg_type, NeverType)
                if self._has_type_vars(arg_type):
                    # Rename the argument's rigid variables so they cannot
                    # collide with the callee's; keep inference placeholders
                    # (see _check_constructor_call), so ``g(Leaf, x)`` for a
                    # generic ``g[T](t: Tree[T], x: T)`` binds ``T``.
                    open_arguments.append((expected_type, arg.value.location))
                    arg_type = self._freshen_type_vars(
                        arg_type,
                        f"__arg{i}_",
                        self._placeholder_identity_mapping(arg_type),
                    )
                # A method call's receiver is not an argument the caller wrote.
                label = (
                    f"Argument {i + 1}"
                    if expr._method_call is None
                    else ("Receiver" if i == 0 else f"Argument {i}")
                )
                accepted = (
                    self._types_compatible_with_subs(expected_type, arg_type, subs)
                    if use_subs
                    else self._types_compatible(expected_type, arg_type)
                )
                if i == 0:
                    target = self._first_argument_target(
                        expr, arg.value, arg_type, accepted, env
                    )
                    if target is not None:
                        return self._check_overloaded_call(expr, target, env)
                resolved = (
                    self._apply_substitutions(expected_type, subs)
                    if use_subs and not accepted
                    else expected_type
                )
                if not accepted and not self._misses_await(
                    arg.value,
                    resolved,
                    arg_type,
                    alone=expr._method_call is None or i > 0,
                ):
                    mismatches.append(
                        self._error(
                            f"{label} type mismatch: {_mismatch(resolved, arg_type)}"
                            + self._lambda_effect_cause(
                                resolved, arg_type, arg.value, env
                            )
                            + self._mismatch_hint(resolved, arg_type)
                            + self._int_argument_hint(expected_type, arg_type, slots),
                            arg.value.location,
                        )
                    )
                self._record_expected_runtime_type(
                    arg.value,
                    self._apply_substitutions(expected_type, subs),
                )

        self._settle_called(func_expr, func_type, subs, expr.location)
        # A later argument can settle the type an earlier argument expects,
        # as in `apply(show, 2.0)` or `pick(json_decode(text), fallback)`.
        self._settle_call_argument_types((arg.value for arg in arguments), subs)

        if has_never_arg:
            return NeverType()

        # Apply substitutions to the return type for a concrete result.
        if use_subs and subs:
            result_type = self._apply_substitutions(func_type.return_type, subs)
        else:
            result_type = func_type.return_type
        if self._has_type_vars(func_type.return_type):
            expr._generic_call = _GenericCall(func_type, slots, subs)
        if mismatches:
            expected_result = self._as_expected(expr, result_type, mismatches)
            if expected_result is not result_type:
                return expected_result
        self._validate_call_collections(
            result_type, expr.location, open_arguments, subs
        )
        return result_type

    def _settle_called(
        self,
        callee: Expression,
        func_type: FuncType,
        subs: dict[str, Type],
        location: SourceLocation,
    ) -> None:
        """Record the types that a call gives the type variables of *callee*."""
        target = callee._generic_target
        if target is not None:
            callee._generic_callee = True
            self._record_call_instance(callee, target, subs, location)
        self._record_builtin_callee_type(callee, func_type, subs)
        self._settle_callee(callee, subs)

    def _validate_call_collections(
        self,
        result_type: Type,
        location: SourceLocation,
        open_arguments: list[tuple[Type, SourceLocation]],
        subs: dict[str, Type],
    ) -> None:
        """Reject a call that settles a keyed collection on a type it cannot hold.

        *open_arguments* are the parameter types of the arguments that left a
        type open, with where each argument is written.
        """
        reported = len(self.errors)
        self._validate_keyed_collection_type(result_type, location)
        if len(self.errors) == reported:
            for param_type, argument_location in open_arguments:
                self._validate_keyed_collection_type(
                    self._apply_substitutions(param_type, subs), argument_location
                )

    def _record_call_instance(
        self,
        callee: Expression,
        target: GenericSignature,
        substitutions: dict[str, Type],
        location: SourceLocation,
    ) -> None:
        """Record the type arguments *substitutions* gives a call of *callee*."""
        instance = self._generic_instance(target, substitutions)
        previous = callee._generic_instance
        if previous is None or not any(
            map(self._reopens, previous.type_args, instance.type_args)
        ):
            callee._generic_instance = instance
        self._check_instance_bounds(target, instance.type_args, location)

    def _record_builtin_callee_type(
        self, callee: Expression, func_type: FuncType, substitutions: dict[str, Type]
    ) -> None:
        """Record the types a polymorphic builtin is called at.

        A backend whose numbers do not tell Int from Float needs them to pick
        the arithmetic for `add(a, b)` or `x |> divide(y)`.
        """
        if callee._resolved_builtin_name is not None and substitutions:
            callee._expected_runtime_type = self._apply_substitutions(
                func_type, substitutions
            )

    def _reopens(self, recorded: Type | None, type_: Type) -> bool:
        """Whether effect inference would replace *recorded* by an open *type_*.

        It re-checks a callee without the arguments that settled its type.
        """
        return (
            self._effect_inference_depth > 0
            and recorded is not None
            and self._has_type_vars(type_)
            and not self._has_type_vars(recorded)
        )

    def _settle_callee(
        self, callee: Expression, substitutions: dict[str, Type]
    ) -> None:
        """Settle the types that only the call of a computed *callee* decides.

        In `id(to_string)(2.0)` the outer call says what `to_string` takes.
        """
        if not isinstance(callee, Identifier) and callee._generic_target is None:
            self._settle_from_part(callee, substitutions)

    def _settle_from_part(
        self, expr: Expression, substitutions: dict[str, Type]
    ) -> None:
        """Settle *expr* from what the use of a part of its value decides."""
        type_ = expr._resolved_type
        if substitutions and isinstance(type_, Type):
            self._settle_open(expr, self._apply_substitutions(type_, substitutions))

    def _settle_open(self, expr: Expression, expected: Type) -> None:
        """Settle *expr* if its type is open; what uses its value widens it."""
        type_ = expr._resolved_type
        if isinstance(type_, Type) and self._has_type_vars(type_):
            self._record_expected_runtime_type(expr, expected)
            expr._float_promotion = None

    def _settle_operands(self, expr: Expression, expected: Type) -> None:
        """Settle an operand whose value, or part of it, is the value of *expr*."""
        if isinstance(expr, (FieldAccess, IndexAccess)):
            substitutions: dict[str, Type] = {}
            part = expr._resolved_type
            if isinstance(part, Type) and self._types_compatible_with_subs(
                part, expected, substitutions
            ):
                self._settle_from_part(expr.target, substitutions)
        elif isinstance(expr, AwaitExpr):
            self._settle_open(expr.expr, AsyncType(expected))
        elif isinstance(expr, PropagateExpr):
            wrapper = expr.operand._resolved_type
            if isinstance(wrapper, OptionType):
                self._settle_open(expr.operand, OptionType(expected))
            elif isinstance(wrapper, ResultType):
                self._settle_open(expr.operand, ResultType(expected, wrapper.err_type))
        elif isinstance(expr, BinaryOp) and isinstance(expected, ListType):
            self._settle_open(expr.left, expected)
            self._settle_open(expr.right, expected)

    def _settle_pipeline(self, expr: Pipeline, stages: int, expected: Type) -> None:
        """Settle what the first *stages* stages of *expr* left open.

        *expected* is the type their value is used at. A stage is a call, and
        the value piped into it is one of its arguments.
        """
        if stages == 0:
            self._settle_open(expr.initial, expected)
            return
        stage = expr.stages[stages - 1]
        result = stage._resolved_type
        substitutions: dict[str, Type] = {}
        if (
            isinstance(result, Type)
            and self._has_type_vars(result)
            and self._types_compatible_with_subs(result, expected, substitutions)
        ):
            if stage._call is not None:
                self._settle_open(stage._call, expected)
            else:
                self._settle_generic_call(stage, expected)
                self._settle_callee(stage.function, substitutions)
                self._settle_call_argument_types(stage.arguments, substitutions)
            self._settle_pipeline(
                expr,
                stages - 1,
                self._apply_substitutions(stage._piped_type, substitutions),
            )

    def _settle_call_argument_types(
        self, arguments: Iterable[Expression], substitutions: dict[str, Type]
    ) -> None:
        if not substitutions:
            return
        for argument in arguments:
            expected = argument._expected_runtime_type
            if isinstance(expected, Type) and self._has_type_vars(expected):
                self._record_expected_runtime_type(
                    argument, self._apply_substitutions(expected, substitutions)
                )

    # -----------------------------------------------------------------
    # Method-call syntax (proposal 0006): `receiver.name(args)`
    # -----------------------------------------------------------------

    def _resolve_method_call(self, expr: FunctionCall, env: TypeEnv) -> Type | None:
        """Rewrite `receiver.name(args)` into an ordinary call, if it is one.

        Returns ``None`` when the callee is a module member or a field, which
        the ordinary call path handles; otherwise the call's type, after the
        call has been rewritten in place to ``chosen(receiver, args)`` so every
        later pass and backend sees a plain call.
        """
        callee = expr.function
        assert isinstance(callee, FieldAccess)
        target = callee.target
        if isinstance(target, (Identifier, TypeIdentifier)) and isinstance(
            env.lookup(target.name), ModuleType
        ):
            return None
        errors_before = len(self.errors)
        self._access_checked = callee
        receiver_type = self._check_receiver(target, env)
        if len(self.errors) > errors_before:
            return _ANY_TYPE
        if isinstance(receiver_type, (AnyType, ModuleType)):
            return None
        if isinstance(receiver_type, UserType):
            field_types, _missing = self._resolved_variant_field_types(
                receiver_type, callee.field_name
            )
            if field_types:
                return None

        method_name = callee.field_name
        chosen = self._method_target(method_name, receiver_type)
        if chosen is None and isinstance(receiver_type, AsyncType):
            # Reported again only where the call is checked again.
            self._await_result(target, receiver_type)
            for arg in expr.arguments:
                if not self._needs_context(arg.value, env):
                    self._check_expression(arg.value, env)
            return _ANY_TYPE
        if (
            chosen == _CallTarget("map_get", True)
            and len(expr.arguments) == 2
            and "map_get_or" in self._builtin_env.bindings
        ):
            # `m.get(key, default)`: the value, or the default, as Python's
            # dict.get; `m.get(key)` stays an Option.
            chosen = _CallTarget("map_get_or", True)
        if chosen is None:
            if not callee._method_error_reported:
                candidates = self._method_names_for(receiver_type)
                name_location = callee.name_location or callee.location
                hint, fixes = _rename_fixes(
                    method_name, candidates, callee.name_location
                )
                hint, fixes = self._kept_meaning(
                    expr, method_name, receiver_type, expr.arguments, hint, fixes
                )
                if method_name == "join" and isinstance(receiver_type, StringType):
                    # Python's `", ".join(parts)`.
                    hint = (
                        " Geno joins from the list: write parts.join(separator), "
                        'as in words.join(", ")'
                    )
                    fixes = expr._rewrite_fix
                special = _method_habit_hint(method_name, receiver_type)
                if special is not None and not fixes:
                    hint, fixes = special, ()
                self._error(
                    f"Type {receiver_type} has no method "
                    f"'{method_name}'{'.' if hint else ''}{hint}",
                    name_location,
                    ErrorCode.TYPE_UNKNOWN_FIELD,
                    fixes,
                )
                callee._method_error_reported = True
            errors_before_args = len(self.errors)
            for arg in expr.arguments:
                self._check_expression(arg.value, env)
            # With no method there is no parameter type to give a lambda
            # argument: an error that says so only repeats this one.
            self.errors[errors_before_args:] = [
                error
                for error in self.errors[errors_before_args:]
                if not str(getattr(error, "message", "")).startswith(
                    "Cannot infer the type of lambda parameter"
                )
            ]
            return _ANY_TYPE

        if self.binding_types is not None and callee.name_location is not None:
            function = "" if chosen.builtin else chosen.name
            self.member_uses.append((callee.name_location, "", function))
        receiver_param = next(iter(self._target_param_names(chosen)), None)
        named = any(arg.name is not None for arg in expr.arguments)
        expr._method_call = method_name
        expr.function = self._global_callee(chosen, callee.location)
        expr.arguments = [
            CallArg(name=receiver_param if named else None, value=target),
            *expr.arguments,
        ]
        return self._check_function_call(expr, env)

    def _global_callee(
        self, target: _CallTarget, location: SourceLocation
    ) -> Identifier:
        """The callee of a call resolved to the top-level function or builtin."""
        callee = Identifier(name=target.name, location=location)
        callee._global_callee = True
        callee._builtin_callee = (
            target.builtin and target.name in self._user_defined_names
        )
        return callee

    def _call_parameter_info(
        self, callee: Expression, env: TypeEnv
    ) -> CallParameterInfo:
        """The parameter names and defaults of what *callee* calls in scope *env*."""
        if isinstance(callee, Identifier) and callee._trait is not None:
            params = self._trait_method_params(callee._trait, callee.name)
            defaults = sum(param.default_value is not None for param in params)
            names = tuple(param.name for param in params)
            return CallParameterInfo(callee.name, defaults, names, callee.name)
        if isinstance(callee, Identifier) and callee._builtin_callee:
            names = tuple(self._target_param_names(_CallTarget(callee.name, True)))
            return CallParameterInfo(callee.name, 0, names, callee.name)
        return resolve_call_parameter_info(
            callee,
            self.func_param_names,
            self._module_param_names,
            self.func_default_counts,
            self._module_default_counts,
            lexical_env=env,
            global_env=self.global_env,
        )

    def _name_env(self, expr: Expression, env: TypeEnv) -> TypeEnv:
        """The environment the name *expr* is looked up in, from scope *env*."""
        if type(expr) is Identifier:
            if expr._builtin_callee:
                return self._builtin_env
            if expr._global_callee:
                return self.global_env
        return env

    def _overload_target(
        self, expr: FunctionCall, first_type: Type, env: TypeEnv
    ) -> _CallTarget | None:
        """What `x.name(args)` would call, for a `name(x, args)` that rejects `x`.

        Proposal 0010: a free call whose first argument the named top-level
        function or builtin cannot take is resolved as the method call it
        spells, so `map(opt, f)` calls `option_map` and `length(m)` calls
        `map_size`. It is consulted only where the call would otherwise be
        rejected, so no program that checks without it changes meaning.
        """
        callee = expr.function
        if (
            not isinstance(callee, Identifier)
            or callee._builtin_callee
            or expr._method_call is not None
        ):
            return None
        if not expr.arguments or expr.arguments[0].name is not None:
            return None
        if isinstance(first_type, (AnyType, NeverType, TypeVar)):
            return None
        name = callee.name
        scope: TypeEnv | None = env
        while scope is not None and name not in scope.bindings:
            scope = scope.parent
        if scope is not self.global_env:
            return None  # a local binding is not overloaded
        chosen = self._method_target(name, first_type)
        if chosen is None or chosen == _CallTarget(
            name, name not in self._user_defined_names
        ):
            return None
        # Only a function that takes as many arguments as the call writes:
        # `max(xs)` is `xs.max()`, but `max(xs, 2, 3)` stays a call of `max`.
        chosen_type = self._target_type(chosen)
        written = len(expr.arguments)
        if not (
            isinstance(chosen_type, FuncType)
            and (
                len(chosen_type.param_types) == written
                or written in _OPTIONAL_ARGUMENT_COUNTS.get(chosen.name, ())
            )
        ):
            return None
        return chosen

    def _first_argument_target(
        self,
        expr: FunctionCall,
        value: Expression,
        type_: Type,
        accepted: bool,
        env: TypeEnv,
    ) -> _CallTarget | None:
        """What a call means whose function may not take its first argument.

        The type that an argument has alone decides, as for a method call, also
        where the function could take it as another one (``_remade``).
        """
        remade = self._remade is not None and self._remade[0] is value
        if accepted and not remade:
            return None
        if remade:
            type_ = cast("tuple[Expression, Type]", self._remade)[1]
        target = self._overload_target(expr, type_, env)
        if target is not None and remade:
            value._context_type = None
            self._check_expression(value, env)
        return target

    def _check_overloaded_call(
        self, expr: FunctionCall, target: _CallTarget, env: TypeEnv
    ) -> Type:
        """Check *expr* again as a call of *target* (see ``_overload_target``)."""
        expr.function._generic_callee = True  # not a function used as a value
        if self.binding_types is not None and target.builtin:
            # The program's function of the name is not used, nor its parameters.
            names = [arg._name_location for arg in expr.arguments]
            for location in (expr.function.location, *names):
                if location is not None:
                    self.member_uses.append((location, "", ""))
        expr.function = self._global_callee(target, expr.function.location)
        self._known_receiver = (expr.arguments[0].value, env)
        return self._check_function_call(expr, env)

    def _method_target(
        self, method_name: str, receiver_type: Type
    ) -> _CallTarget | None:
        """Choose the function a method call on *receiver_type* calls.

        In order: a trait method implemented for the receiver, a function the
        program defines or imports whose first parameter accepts it, the
        receiver type's own builtin (`option_map` for an Option), and any
        other builtin whose first parameter accepts it. A local variable of
        the name is never chosen, and hides none of these; nor does a function
        of the program that does not accept the receiver (spec 7.5.1).
        """
        if method_name in self.trait_methods and self._receiver_implements(
            method_name, receiver_type
        ):
            return _CallTarget(method_name, False)

        if (
            method_name in self._user_defined_names
            and method_name not in self._ambiguous_imported_names
            and method_name not in self._ambiguous_reexports
            and self._first_param_accepts(
                self.global_env.lookup(method_name), receiver_type
            )
        ):
            return _CallTarget(method_name, False)

        builtin = self._builtin_method(method_name, receiver_type)
        return None if builtin is None else _CallTarget(builtin, True)

    def _builtin_method(self, method_name: str, receiver_type: Type) -> str | None:
        """The builtin a method call on *receiver_type* calls, if there is one."""
        builtins = self._builtin_env.bindings
        if method_name == "length":
            # `length` is checked specially: it takes a list, string or array.
            special = (
                "length"
                if isinstance(
                    receiver_type, (ListType, StringType, BytesType, ArrayType)
                )
                else _LENGTH_METHODS.get(type(receiver_type))
            )
            if special in builtins:
                return special
        if (
            method_name == "sum"
            and isinstance(receiver_type, ListType)
            and isinstance(receiver_type.element_type, FloatType)
            and "float_sum" in builtins
        ):
            # `sum` takes a List[Int]; a List[Float] sums from 0.0.
            return "float_sum"

        prefix = _METHOD_PREFIXES.get(type(receiver_type), "")
        for name in (f"{prefix}_{method_name}", method_name):
            if self._first_param_accepts(builtins.get(name), receiver_type):
                return name
        return None

    def _receiver_implements(self, method_name: str, receiver_type: Type) -> bool:
        for trait_name, _trait_def in self.trait_methods.get(method_name, []):
            if isinstance(receiver_type, TypeParam):
                if receiver_type.has_bound(trait_name):
                    return True
                continue
            if self._impl_for(trait_name, receiver_type) is not None:
                return True
        return False

    def _first_param_accepts(self, func_type: Type | None, receiver_type: Type) -> bool:
        if not isinstance(func_type, FuncType) or not func_type.param_types:
            return False
        first = self._freshen_type_vars(func_type.param_types[0], "__method_")
        actual = receiver_type
        if self._has_type_vars(actual):
            actual = self._freshen_type_vars(actual, "__receiver_")
        return self._types_compatible_with_subs(first, actual, {})

    def _target_type(self, target: _CallTarget) -> Type | None:
        env = self._builtin_env if target.builtin else self.global_env
        return env.lookup(target.name)

    def _target_param_names(self, target: _CallTarget) -> Sequence[str]:
        if target.builtin:
            return self.builtin_types[target.name][1]
        return self.func_param_names.get(target.name, ())

    def _method_names_for(self, receiver_type: Type) -> list[str]:
        """Method names a call on *receiver_type* could use, for suggestions."""
        names: set[str] = set()
        prefix = _METHOD_PREFIXES.get(type(receiver_type))
        for name in self.builtin_types:
            if prefix is not None and name.startswith(prefix + "_"):
                names.add(name[len(prefix) + 1 :])
            elif self._first_param_accepts(
                self._builtin_env.lookup(name), receiver_type
            ):
                names.add(name)
        for name in self._user_defined_names:
            if self._first_param_accepts(self.global_env.lookup(name), receiver_type):
                names.add(name)
        for method_name in self.trait_methods:
            if self._receiver_implements(method_name, receiver_type):
                names.add(method_name)
        if isinstance(receiver_type, (ListType, StringType, BytesType, ArrayType)) or (
            type(receiver_type) in _LENGTH_METHODS
        ):
            # `length` is resolved specially for these (`_method_target`).
            names.add("length")
        return sorted(names)

    def _validate_special_builtin_named_args(
        self,
        call_args: list[CallArg],
        param_names: list[str],
        location: SourceLocation,
    ) -> None:
        """Validate names for builtin calls that bypass normal call checking."""
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            if arg.name is not None:
                if arg.name not in param_names:
                    self._error(_unknown_parameter(arg.name, param_names), location)
                    continue
                pos = param_names.index(arg.name)
                if pos in used_positions:
                    self._error(
                        f"Duplicate argument for parameter: {arg.name}", location
                    )
                    continue
                used_positions.add(pos)
            else:
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index >= len(param_names):
                    self._error("Too many positional arguments", location)
                    continue
                used_positions.add(positional_index)
                positional_index += 1

    def _reorder_call_args(
        self,
        call_args: list[CallArg],
        param_names: list[str],
        param_types: tuple[Type, ...],
        location: SourceLocation,
    ) -> list[CallArg | None]:
        """Reorder call arguments to match parameter order."""
        result: list[CallArg | None] = [None] * len(param_names)
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            if arg.name is not None:
                # Named argument
                if arg.name not in param_names:
                    self._error(_unknown_parameter(arg.name, param_names), location)
                    # Check the value as the suggested parameter's, so the call
                    # does not also report that parameter as missing.
                    suggested = _suggested_parameter(arg.name, param_names)
                    if suggested is not None and (
                        param_names.index(suggested) not in used_positions
                        and not any(other.name == suggested for other in call_args)
                    ):
                        pos = param_names.index(suggested)
                        result[pos] = arg
                        used_positions.add(pos)
                    continue
                pos = param_names.index(arg.name)
                if pos in used_positions:
                    self._error(
                        f"Duplicate argument for parameter: {arg.name}", location
                    )
                    continue
                result[pos] = arg
                used_positions.add(pos)
            else:
                # Positional argument
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index < len(param_names):
                    result[positional_index] = arg
                    used_positions.add(positional_index)
                    positional_index += 1

        return result

    def _try_reorder_call_args(
        self, call_args: list[CallArg], param_names: list[str]
    ) -> list[CallArg | None] | None:
        """Best-effort reordering used while selecting overloaded trait methods."""
        result: list[CallArg | None] = [None] * len(param_names)
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            if arg.name is not None:
                if arg.name not in param_names:
                    return None
                pos = param_names.index(arg.name)
                if pos in used_positions:
                    return None
                result[pos] = arg
                used_positions.add(pos)
            else:
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index >= len(param_names):
                    return None
                result[positional_index] = arg
                used_positions.add(positional_index)
                positional_index += 1

        return result

    def _check_index_access(self, expr: IndexAccess, env: TypeEnv) -> Type:
        """Type check index access."""
        target_type = self._check_expression(expr.target, env)
        index_type = self._check_expression(expr.index, env)

        if isinstance(target_type, ListType):
            if not self._usable_as(index_type, IntType):
                self._error(f"List index must be Int, got {index_type}", expr.location)
            return target_type.element_type
        elif isinstance(target_type, ArrayType):
            if not self._usable_as(index_type, IntType):
                self._error(f"Array index must be Int, got {index_type}", expr.location)
            return target_type.element_type
        elif isinstance(target_type, StringType):
            if not self._usable_as(index_type, IntType):
                self._error(
                    f"String index must be Int, got {index_type}", expr.location
                )
            return StringType()
        elif isinstance(target_type, BytesType):
            if not self._usable_as(index_type, IntType):
                self._error(f"Bytes index must be Int, got {index_type}", expr.location)
            return _INT_TYPE
        elif isinstance(target_type, MapType):
            if not self._types_compatible(target_type.key_type, index_type):
                self._error(
                    f"Map key type mismatch: {_mismatch(target_type.key_type, index_type)}",
                    expr.location,
                )
            elif self._has_type_vars(target_type.key_type):
                self._validate_hashable_key_type(
                    "Map", "key", index_type, expr.location
                )
            return target_type.value_type
        elif isinstance(target_type, TupleType):
            # Each element has its own type, so the index must be a literal.
            arity = len(target_type.element_types)
            if not isinstance(expr.index, IntegerLiteral):
                self._error(
                    f"A tuple index must be a number written in the source, as in "
                    f"pair.0 or pair[1]; this tuple has {arity} elements",
                    expr.location,
                )
                return _ANY_TYPE
            position = expr.index.value
            if not 0 <= position < arity:
                self._error(
                    f"Tuple index {position} is out of range for "
                    f"{target_type}, which has {arity} elements",
                    expr.location,
                )
                return _ANY_TYPE
            return target_type.element_types[position]
        elif self._already_reported(target_type):
            return target_type
        else:
            if isinstance(target_type, AsyncType):
                self._await_result(expr.target, target_type)
                return _ANY_TYPE
            self._error(
                f"Cannot index into {target_type}"
                + _index_read_hint(
                    target_type, getattr(expr, "_compound_operator", None)
                ),
                expr.location,
            )
            return AnyType()

    def _check_field_access(self, expr: FieldAccess, env: TypeEnv) -> Type:
        """Type check field access.

        For multi-variant types, the field must exist on ALL variants
        to be safely accessible without pattern matching.
        Handles qualified module access (Foo.symbol) when target is a module.
        """
        is_stage = expr is self._stage_checked
        self._access_checked = expr
        target_type = self._check_expression(expr.target, env)
        if expr._method_error_reported:
            return _ANY_TYPE

        # Qualified module access: Foo.symbol
        if isinstance(target_type, ModuleType):
            # Find the namespace (could be alias or module name)
            from .ast_nodes import Identifier

            ns_name = (
                expr.target.name
                if isinstance(expr.target, Identifier)
                else target_type.module_name
            )
            if ns_name in self._module_exports:
                ambiguous = self._module_ambiguous_names[ns_name].get(expr.field_name)
                if ambiguous is not None:
                    self._error(ambiguous, expr.location, ErrorCode.TYPE_UNDEFINED_FUNC)
                sym_type = self._module_exports[ns_name].get(expr.field_name)
                if isinstance(sym_type, FuncType) and sym_type.unavailable is not None:
                    self._error(sym_type.unavailable, expr.location)
                if sym_type is not None:
                    target = self._generic_target(expr, env)
                    if target is not None:
                        return self._refer_to_generic(expr, target, sym_type)
                    return sym_type
            self._error(
                f"Module '{ns_name}' has no exported symbol '{expr.field_name}'",
                expr.location,
                ErrorCode.TYPE_UNKNOWN_FIELD,
            )
            return AnyType()

        if isinstance(target_type, UserType):
            field_types, missing_variants = self._resolved_variant_field_types(
                target_type,
                expr.field_name,
            )
            variant_count = len(field_types) + len(missing_variants)
            if missing_variants and variant_count > 1:
                self._error(
                    f"Field '{expr.field_name}' does not exist on all variants "
                    f"of '{target_type.name}' (missing on: "
                    f"{', '.join(missing_variants)}); use pattern matching "
                    f"to access variant-specific fields",
                    expr.location,
                    ErrorCode.TYPE_UNKNOWN_FIELD,
                )
                return AnyType()
            if field_types:
                self._record_field_use(expr.field_name, expr.name_location, target_type)
                field_type = self._consistent_field_type(
                    target_type,
                    expr.field_name,
                    field_types,
                    expr.location,
                )
                if field_type is not None:
                    return field_type

        if self._already_reported(target_type):
            return target_type
        known_fields: set[str] = set()
        if isinstance(target_type, UserType):
            info = self._user_type_info(target_type)
            if info is not None:
                for variant_fields in info.variants.values():
                    known_fields.update(name for name, _type in variant_fields)
        hint, fixes = _rename_fixes(
            expr.field_name, known_fields, expr.name_location, operation=False
        )
        if isinstance(target_type, AnyType) or is_stage:
            # Nothing is known about the receiver, or the access is a pipeline
            # stage, which is called as it stands: `()` would call it twice.
            pass
        elif (
            not hint
            and expr.field_name not in known_fields
            and self._method_target(expr.field_name, target_type) is not None
        ):
            # `xs.length` (JavaScript, Java): a method is called with ().
            hint = f" '{expr.field_name}' is a method: call it with ()"
            after_name = expr.name_location
            fixes = (
                ()
                if after_name is None
                else (
                    insert_fix(
                        "Add ()",
                        [(_shifted(after_name, len(expr.field_name)), "()")],
                    ),
                )
            )
        elif not hint and expr.field_name not in known_fields:
            # `xs.len`, `s.size` (Python, Go, Java): another language's name
            # for a method.
            method = next(
                (
                    name
                    for name in _FOREIGN_NAMES.get(expr.field_name, ())
                    if self._method_target(name, target_type) is not None
                ),
                None,
            )
            if method is not None:
                hint = f" Geno calls it as a method: {method}()"
                if expr.name_location is not None:
                    fixes = (
                        replace_fix(
                            expr.name_location,
                            expr.field_name,
                            f"{method}()",
                            f"Write {method}()",
                        ),
                    )
        self._error(
            f"Unknown field '{expr.field_name}' on type {target_type}"
            f"{'.' if hint else ''}{hint}",
            expr.name_location or expr.location,
            ErrorCode.TYPE_UNKNOWN_FIELD,
            fixes,
        )
        return AnyType()

    def _resolved_variant_field_types(
        self, target_type: UserType, field_name: str
    ) -> tuple[list[tuple[str, Type]], list[str]]:
        """Return resolved field types per variant plus any missing variants."""
        type_info = self._user_type_info(target_type)
        if type_info is None:
            return [], []

        substitutions = {
            param: arg
            for param, arg in zip(type_info.type_params, target_type.type_args)
        }
        field_types: list[tuple[str, Type]] = []
        missing_variants: list[str] = []

        for variant_name, variant_fields in type_info.variants.items():
            for candidate_name, candidate_type in variant_fields:
                if candidate_name == field_name:
                    field_types.append(
                        (
                            variant_name,
                            self._substitute_type_vars(candidate_type, substitutions),
                        )
                    )
                    break
            else:
                missing_variants.append(variant_name)

        return field_types, missing_variants

    def _consistent_field_type(
        self,
        target_type: UserType,
        field_name: str,
        field_types: list[tuple[str, Type]],
        location: SourceLocation,
    ) -> Type | None:
        """Return the shared field type when every variant agrees on it."""
        first_variant, expected_type = field_types[0]
        mismatched = [
            (variant_name, variant_type)
            for variant_name, variant_type in field_types[1:]
            if variant_type != expected_type
        ]
        if not mismatched:
            return expected_type

        details = ", ".join(
            [f"{first_variant}: {expected_type}"]
            + [
                f"{variant_name}: {variant_type}"
                for variant_name, variant_type in mismatched
            ]
        )
        self._error(
            f"Field '{field_name}' has inconsistent types across variants "
            f"of '{target_type.name}' ({details}); use pattern matching "
            f"to access variant-specific fields",
            location,
        )
        return None

    def _check_propagate_expr(self, expr: PropagateExpr, env: TypeEnv) -> Type:
        """Type check the ? propagation operator."""
        operand_type = self._check_expression(expr.operand, env)

        if self._lambda_propagations is not None and isinstance(
            operand_type, (OptionType, ResultType)
        ):
            # A lambda's return type is inferred after its body. Keep its own
            # propagation obligations instead of consulting an outer function.
            self._lambda_propagations.append((expr, operand_type))
            return (
                operand_type.value_type
                if isinstance(operand_type, OptionType)
                else operand_type.ok_type
            )

        if self.current_return_type is None:
            self._error("'?' operator used outside of a function", expr.location)
            return AnyType()

        if isinstance(operand_type, OptionType):
            if not isinstance(self.current_return_type, OptionType):
                hint = (
                    ". Turn the Option into a Result first, naming the error for "
                    'None: value.to_result("missing ...")?'
                    if isinstance(self.current_return_type, ResultType)
                    else ""
                )
                self._error(
                    f"'?' on {operand_type} requires enclosing function "
                    f"to return Option type, but it returns {self.current_return_type}"
                    f"{hint}",
                    expr.location,
                )
            return operand_type.value_type

        elif isinstance(operand_type, ResultType):
            if not isinstance(self.current_return_type, ResultType):
                hint = (
                    ". Turn the Result into an Option first, dropping the error: "
                    "value.to_option()?"
                    if isinstance(self.current_return_type, OptionType)
                    else ""
                )
                self._error(
                    f"'?' on {operand_type} requires enclosing function "
                    f"to return Result type, but it returns {self.current_return_type}"
                    f"{hint}",
                    expr.location,
                )
            elif not self._types_strictly_compatible(
                self.current_return_type.err_type, operand_type.err_type
            ):
                self._error(
                    "Error type mismatch in '?': function returns "
                    + _mismatch(
                        self.current_return_type.err_type,
                        operand_type.err_type,
                        "Result[_, {}] but '?' propagates {}",
                    )
                    + ". Convert the error first: value.map_err(fn(e) -> ...)?",
                    expr.location,
                )
            self._record_propagated_type(expr, operand_type, self.current_return_type)
            return operand_type.ok_type

        elif self._already_reported(operand_type):
            return operand_type

        elif isinstance(operand_type, AsyncType):
            self._await_result(expr.operand, operand_type)
            return _ANY_TYPE

        else:
            self._error(
                f"'?' operator requires Option or Result type, got {operand_type}",
                expr.location,
            )
            return AnyType()

    def _record_propagated_type(
        self, expr: PropagateExpr, propagated: Type, return_type: Type
    ) -> None:
        """Widen the `Err` that `?` returns to the function's error type (#137)."""
        if isinstance(propagated, ResultType) and isinstance(return_type, ResultType):
            shape = self._promotion_shape(return_type.err_type, propagated.err_type)
            expr._propagated_promotion = None if shape is None else ("R", None, shape)

    def _check_with_expr(self, expr: WithExpr, env: TypeEnv) -> Type:
        """Type check a with expression: expr with (field: val, ...)"""
        target_type = self._check_expression(expr.target, env)

        if not isinstance(target_type, UserType):
            if not self._already_reported(target_type):
                self._error(
                    f"'with' expression requires a user-defined type, got {target_type}",
                    expr.location,
                )
            return AnyType()

        type_info = self._user_type_info(target_type)
        if not type_info:
            hint = _suggest_name(target_type.name, self.type_defs.keys())
            self._error(
                f"Unknown type '{target_type.name}' in 'with' expression{hint}",
                expr.location,
            )
            return AnyType()

        # Only allow `with` on single-variant types where fields are unambiguous
        if len(type_info.variants) != 1:
            self._error(
                f"'with' expression requires a single-variant type, "
                f"but '{target_type.name}' has {len(type_info.variants)} variants",
                expr.location,
            )
            return AnyType()

        substitutions = {
            param: arg
            for param, arg in zip(type_info.type_params, target_type.type_args)
        }
        all_fields: dict[str, Type] = {}
        for variant_fields in type_info.variants.values():
            for field_name, field_type in variant_fields:
                all_fields[field_name] = self._substitute_type_vars(
                    field_type, substitutions
                )

        for (field_name, _value), location in zip(
            expr.updates, expr._field_name_locations
        ):
            if field_name in all_fields:
                self._record_field_use(field_name, location, target_type)

        updated: set[str] = set()
        for (field_name, value_expr), location in zip_longest(
            expr.updates, expr._field_name_locations
        ):
            if field_name in updated:
                self._error(
                    f"Field '{field_name}' appears twice in this 'with'",
                    value_expr.location,
                )
            updated.add(field_name)
            if field_name not in all_fields:
                hint, fixes = _rename_fixes(
                    field_name, all_fields, location, operation=False
                )
                self._error(
                    f"Unknown field '{field_name}' on type {target_type}"
                    f"{'.' if hint else ''}{hint}",
                    location or value_expr.location,
                    ErrorCode.TYPE_UNKNOWN_FIELD,
                    fixes,
                )
                continue
            expected_type = all_fields[field_name]
            value_type = self._check_as(value_expr, expected_type, env)
            self._record_expected_runtime_type(value_expr, expected_type)
            if not self._types_strictly_compatible(expected_type, value_type):
                self._error(
                    f"Field '{field_name}' {_mismatch(expected_type, value_type, 'expects {}, got {}')}"
                    + self._lambda_effect_cause(
                        expected_type, value_type, value_expr, env
                    ),
                    value_expr.location,
                )

        return target_type

    def _check_list_comprehension(self, expr: ListComprehension, env: TypeEnv) -> Type:
        """Type check a list comprehension: [expr for var: Type in iterable if cond]."""
        iterable_type = self._check_expression(expr.iterable, env)
        iterable_type = self._await_result(expr.iterable, iterable_type, alone=True)
        if not isinstance(iterable_type, ListType):
            if not self._already_reported(iterable_type):
                self._error(
                    f"List comprehension requires List iterable, got {iterable_type}",
                    expr.iterable.location,
                )
            elem_type: Type = AnyType()
        else:
            elem_type = iterable_type.element_type

        # Bind loop variable in a child env
        comp_env = env.child()
        if isinstance(expr.var_type, InferredType):
            expr.var_type._inferred = elem_type
        var_type = self._resolve_type(expr.var_type)
        if not self._types_strictly_compatible(var_type, elem_type):
            self._error(
                _mismatch(
                    var_type,
                    elem_type,
                    "Loop variable type mismatch: declared {}, iterable has {}",
                ),
                expr.iterable.location,
            )
        self._record_iterated_type(expr.iterable, iterable_type, var_type)
        comp_env.bind(expr.variable, var_type)
        self._record_binding(expr.variable, var_type, expr.location, comp_env)

        outer, self._in_comprehension = self._in_comprehension, True
        # Check condition if present
        if expr.condition is not None:
            cond_type = self._check_expression(expr.condition, comp_env)
            cond_type = self._await_result(expr.condition, cond_type, alone=True)
            if not self._usable_as(cond_type, BoolType):
                self._error(
                    f"Comprehension condition must be Bool, got {cond_type}",
                    expr.condition.location,
                )

        # Check element expression
        result_type = self._check_expression(expr.element_expr, comp_env)
        self._in_comprehension = outer
        return ListType(result_type)

    def _check_await_expr(self, expr: AwaitExpr, env: TypeEnv) -> Type:
        """Type check an await expression."""
        if not self._in_async_function and not self._in_main_function:
            self._error(
                "'await' can only be used inside an async function or main",
                expr.location,
            )
        start = expr._operand_start
        if start is not None:
            self._awaits[start.line, start.column] = expr.location
        errors_before = len(self.errors)
        inner_type = self._check_expression(expr.expr, env)
        if isinstance(inner_type, AsyncType):
            return inner_type.result_type
        if len(self.errors) > errors_before:
            return inner_type  # Such as `await f(1) + 1`, which misplaces it.
        # Permit TypeVar (unresolved at this stage) and AnyType (already in
        # an error state) so we don't stack cascading errors on top of a
        # prior one.
        if isinstance(inner_type, (TypeVar, AnyType)):
            return inner_type
        self._error(
            f"'await' expects an Async[T] value, got {inner_type}",
            expr.location,
        )
        return AnyType()

    def _misses_await(
        self, value: Expression, wanted: Type, type_: Type, *, alone: bool = True
    ) -> bool:
        """Report a ``value`` whose awaited result is what a slot ``wanted``."""
        if not (
            isinstance(type_, AsyncType)
            and self._types_compatible(wanted, type_.result_type)
        ):
            return False
        self._await_result(value, type_, alone=alone)
        return True

    def _await_result(
        self, value: Expression, type_: Type, *, alone: bool = False
    ) -> Type:
        """The type of ``value`` once it is awaited.

        Reports that it is not, if its type is Async. ``alone`` tells that
        nothing follows ``value`` that the `await` would also take.
        """
        if not isinstance(type_, AsyncType):
            return type_
        start = end = None
        name, call, what = None, "the value", "This value is"
        if isinstance(value, FunctionCall):
            start = value._start
            end = _shifted(value._close, 1) if value._close is not None else None
            if isinstance(value.function, Identifier):
                name = value._method_call or value.function.name
            call = f"{name}(...)" if name else "the call"
            what = f"{call} gives" if name else "This call gives"
        elif isinstance(value, Identifier):
            call, what = value.name, f"'{value.name}' is"
        awaited_at = self._awaits.get((start.line, start.column)) if start else None
        form = f"await {call}" if alone and awaited_at is None else f"(await {call})"
        result = type_.result_type
        fixes: tuple[Fix, ...] = ()
        if not (self._in_async_function or self._in_main_function):
            advice = "Only an async function or main can wait for it with 'await'"
        elif self._in_comprehension:
            advice = f"Write {form} in a for loop: a comprehension cannot wait"
        else:
            advice = f"Write {form} to get the {result}"
            if awaited_at is not None:
                advice += ": 'await' takes all that follows it"
            if start is not None and end is not None:
                edits = [(awaited_at or start, "(" if awaited_at else "(await ")]
                if alone and awaited_at is None:
                    edits = [(start, "await ")]
                else:
                    edits.append((end, ")"))
                fixes = (insert_fix(f"Write {form}", edits),)
        self._error(f"{what} {type_}. {advice}", value.location, fixes=fixes)
        return result

    def _check_pipeline(self, expr: Pipeline, env: TypeEnv) -> Type:
        """Type check a pipeline expression."""
        current_type = self._check_expression(expr.initial, env)
        for index, stage in enumerate(expr.stages):
            current_type = self._bounded_type(
                self._check_stage(expr, index, current_type, env), stage.location
            )
        return current_type

    def _check_stage(
        self, expr: Pipeline, index: int, current_type: Type, env: TypeEnv
    ) -> Type:
        """Type check the stage at *index*, into which a *current_type* is piped."""
        stage = expr.stages[index]
        context = expr._context_type if index == len(expr.stages) - 1 else None
        # The expression the piped value is written as: only the first stage
        # receives one; a later stage receives what the stage before returns.
        piped_value = expr.initial if index == 0 else None
        self._stage_checked = stage.function
        placeholders = [isinstance(arg, PlaceholderExpr) for arg in stage.arguments]
        self._stage_receiver = (
            current_type
            if not any(placeholders)
            # `_` with a name can be any parameter, wherever it is written.
            or (placeholders[0] and not (stage.argument_names or [None])[0])
            else _ANY_TYPE
        )
        if stage.argument_names is None:
            checked_as, stage._call = stage._call, None
            stage._trait_method_type = self._resolve_trait_stage(
                stage, current_type, env
            )
            if (
                stage._trait_method_type is None
                and isinstance(stage.function, Identifier)
                and stage.function.name in TYPED_JSON_BUILTINS
                and self._identifier_resolves_to_builtin(
                    stage.function.name, self._name_env(stage.function, env)
                )
            ):
                # Every check of the stage is of one call: the context can
                # settle the type of a `json_decode` checked earlier.
                stage._call = checked_as or stage.as_call()
        # A method cannot be a stage, so a qualified name is resolved first.
        if stage._call is not None and not isinstance(stage.function, FieldAccess):
            return self._check_stage_as_call(
                expr, index, stage._call, current_type, env
            )
        func_type = stage._trait_method_type or self._check_expression(
            stage.function, env
        )
        if (
            isinstance(stage.function, Identifier)
            and stage.function._resolved_builtin_name in MUTATED_ARGUMENTS
        ):
            self._classify_builtin_write(
                stage, mutated_stage_argument(stage, piped_value), env
            )
        if self._already_reported(func_type):
            for arg_expr in stage.arguments:
                if not (
                    isinstance(arg_expr, PlaceholderExpr)
                    or self._needs_context(arg_expr, env)
                ):
                    self._check_expression(arg_expr, env)
            return _ANY_TYPE
        if stage._call is not None:
            return self._check_stage_as_call(
                expr, index, stage._call, current_type, env
            )
        if not isinstance(func_type, FuncType):
            self._error(
                f"Pipeline stage must be function, got {func_type}", stage.location
            )
            return current_type

        if len(func_type.param_types) == 0:
            as_call = self._check_rejected_stage(expr, index, current_type, env)
            if as_call is not None:
                return as_call
            self._error(
                "Pipeline function must take at least one argument", stage.location
            )
            return current_type

        use_subs = self._has_type_vars(func_type)
        subs: dict[str, Type] = {}
        open_arguments: list[tuple[Type, SourceLocation]] = []
        piped_open = self._has_type_vars(current_type)
        if piped_open:
            # As for an argument: the piped value's variables are not the
            # stage function's.
            current_type = self._freshen_type_vars(
                current_type,
                "__pipe_",
                self._placeholder_identity_mapping(current_type),
            )

        placeholder_positions = {
            i
            for i, arg_expr in enumerate(stage.arguments)
            if isinstance(arg_expr, PlaceholderExpr)
        }

        # Build expected argument count based on whether placeholders
        # consume the piped value or whether it is prepended.
        if placeholder_positions:
            expected_arg_count = len(stage.arguments)
        else:
            expected_arg_count = len(stage.arguments) + 1

        max_args = len(func_type.param_types)
        min_args = (
            max_args - self._call_parameter_info(stage.function, env).default_count
        )
        if not min_args <= expected_arg_count <= max_args:
            as_call = self._check_rejected_stage(expr, index, current_type, env)
            if as_call is not None:
                return as_call
            wanted = (
                f"{max_args}" if min_args == max_args else f"{min_args} to {max_args}"
            )
            self._error(
                f"Pipeline stage expects {wanted} arguments, got {expected_arg_count}",
                stage.location,
                ErrorCode.TYPE_WRONG_ARITY,
            )
            return func_type.return_type

        mismatches: list[TypeError] = []
        for param_index in sorted(placeholder_positions or {0}):
            expected_piped_type = func_type.param_types[param_index]
            if piped_open:
                open_arguments.append((expected_piped_type, stage.location))
            accepted = (
                self._types_compatible_with_subs(
                    expected_piped_type, current_type, subs
                )
                if use_subs
                else self._types_compatible(expected_piped_type, current_type)
            )
            if not accepted:
                as_call = self._check_rejected_stage(expr, index, current_type, env)
                if as_call is not None:
                    return as_call
                resolved = self._apply_substitutions(expected_piped_type, subs)
                if (
                    piped_value is not None
                    and not self._has_type_vars(resolved)
                    and self._fits(piped_value, resolved)
                ):
                    self._retype(piped_value, resolved)
                    self._record_expected_runtime_type(piped_value, resolved)
                    current_type = resolved
                    continue
                if piped_value is not None and self._misses_await(
                    piped_value, resolved, current_type, alone=False
                ):
                    return _ANY_TYPE
                mismatches.append(
                    self._error(
                        f"Pipeline type mismatch: function {_mismatch(resolved, current_type, 'expects {}, got {}')}"
                        + self._lambda_effect_cause(
                            resolved, current_type, piped_value, env
                        ),
                        stage.location,
                    )
                )

        # As in a call, the piped value and the other arguments come first:
        # `xs |> fold(_, 0, fn(acc, x) -> acc + x)`.
        shift = 0 if placeholder_positions else 1
        slots = [
            (None if i in placeholder_positions else argument, type_)
            for i, (argument, type_) in enumerate(
                zip(stage.arguments, func_type.param_types[shift:])
            )
        ]
        for i in self._arguments_in_order(
            slots, func_type.return_type, context, subs, env
        ):
            arg_expr = stage.arguments[i]
            if i in placeholder_positions:
                continue

            param_index = i + shift
            expected_type = func_type.param_types[param_index]
            arg_type = self._check_as(
                arg_expr, self._apply_substitutions(expected_type, subs), env
            )
            if self._has_type_vars(arg_type):
                open_arguments.append((expected_type, arg_expr.location))
                arg_type = self._freshen_type_vars(arg_type, f"__pipe{param_index}_")
            accepted = (
                self._types_compatible_with_subs(expected_type, arg_type, subs)
                if use_subs
                else self._types_compatible(expected_type, arg_type)
            )
            if not accepted and 0 not in (placeholder_positions or {0}):
                as_call = self._check_rejected_stage(expr, index, current_type, env)
                if as_call is not None:
                    return as_call
            if not accepted:
                resolved = self._apply_substitutions(expected_type, subs)
                mismatches.append(
                    self._error(
                        f"Pipeline argument type mismatch: {_mismatch(resolved, arg_type)}"
                        + self._lambda_effect_cause(resolved, arg_type, arg_expr, env)
                        + self._int_argument_hint(expected_type, arg_type, slots),
                        stage.location,
                    )
                )
            self._record_expected_runtime_type(
                arg_expr, self._apply_substitutions(expected_type, subs)
            )

        piped = piped_value or PlaceholderExpr(location=stage.location)
        if piped_value is None:
            piped._resolved_type = current_type
            cast(PlaceholderExpr, piped)._piped_stage = expr.stages[index - 1]
        call = _GenericCall(
            func_type,
            [
                *(
                    (piped, func_type.param_types[i])
                    for i in sorted(placeholder_positions or {0})
                ),
                *slots,
            ],
            subs,
        )
        stage._generic_call = None
        if self._has_type_vars(func_type.return_type):
            stage._generic_call = call
            subs = self._stage_as_expected(call, context, mismatches) or subs

        # A stage is a call: a generic stage function and a generic
        # function passed to it are instantiated by its substitution, as
        # in `xs |> List.take(1)` and `xs |> map(show)`.
        self._settle_stage(stage, call, subs)
        current_type = cast(Type, stage._resolved_type)
        self._validate_call_collections(
            current_type, stage.location, open_arguments, subs
        )
        self._settle_pipeline(expr, index, stage._piped_type)
        return current_type

    def _settle_stage(
        self, stage: PipelineStage, call: _GenericCall, subs: dict[str, Type]
    ) -> None:
        """Record the types that *stage*, which means *call*, is used at."""
        function_type = call.function_type
        self._settle_called(stage.function, function_type, subs, stage.location)
        self._settle_call_argument_types(stage.arguments, subs)
        piped_type = cast(Expression, call.slots[0][0])._resolved_type
        positions = [
            index
            for index, argument in enumerate(stage.arguments)
            if isinstance(argument, PlaceholderExpr)
        ] or [0]
        stage._piped_promotions = {
            index: self._promotion_shape(
                self._apply_substitutions(function_type.param_types[index], subs),
                piped_type,
            )
            for index in positions
        }
        stage._piped_type = self._apply_substitutions(
            function_type.param_types[positions[0]], subs
        )
        stage._resolved_type = self._apply_substitutions(
            function_type.return_type, subs
        )

    def _stage_as_expected(
        self,
        call: _GenericCall,
        context: Type | None,
        mismatches: Sequence[TypeError],
    ) -> dict[str, Type] | None:
        """The type arguments of a stage that the type of its result names.

        As in a call (``_as_expected``), only where the piped value and the
        arguments give another type than *context*, and can give that one.
        """
        result = self._apply_substitutions(call.function_type.return_type, call.subs)
        if (
            context is None
            or self._has_type_vars(context)
            or (not mismatches and self._types_strictly_compatible(context, result))
        ):
            return None
        parts = list(self._call_parts(call, context))
        if not parts or not all(self._fits(part, type_) for part, type_ in parts):
            return None
        for error in mismatches:
            self.errors.remove(error)
        for part, type_ in parts:
            self._retype(part, type_)
            self._record_expected_runtime_type(part, type_)
        return self._type_arguments_for(call, context)

    def _check_stage_as_call(
        self,
        expr: Pipeline,
        index: int,
        call: FunctionCall,
        piped_type: Type,
        env: TypeEnv,
    ) -> Type:
        """Type check the stage at *index* as *call*, the call it means."""
        placeholders = [
            argument.value
            for argument in call.arguments
            if isinstance(argument.value, PlaceholderExpr)
        ]
        for placeholder in placeholders:
            placeholder._piped_type = piped_type
            placeholder._piped_value = expr.initial if index == 0 else None
            placeholder._piped_stage = expr.stages[index - 1] if index else None
        stage = expr.stages[index]
        if index == len(expr.stages) - 1:
            call._context_type = expr._context_type
        result = self._check_expression(call, env)
        stage._resolved_type = result
        stage.function = call.function  # the overload the call chose
        stage._piped_type = placeholders[0]._expected_runtime_type or piped_type
        self._settle_pipeline(expr, index, stage._piped_type)
        return result

    def _check_rejected_stage(
        self, expr: Pipeline, index: int, piped_type: Type, env: TypeEnv
    ) -> Type | None:
        """Check a stage its function's type rejects as a call, if that may differ.

        The call `f(x, a)` may mean another function (``_overload_target``),
        have rules of its own (`range(n)`, the `length` of a String), or, in
        `x |> f(a, _)`, take the types of `a` first. Returns None otherwise.
        """
        stage = expr.stages[index]
        call = stage.as_call()
        name = stage.function.name if isinstance(stage.function, Identifier) else ""
        if (
            isinstance(call.arguments[0].value, PlaceholderExpr)
            and self._overload_target(call, piped_type, env) is None
            and not (
                self._identifier_resolves_to_builtin(
                    name, self._name_env(stage.function, env)
                )
                and (
                    (name == "range" and len(call.arguments) in (1, 3))
                    or (name == "sort" and len(call.arguments) == 1)
                    or (
                        name == "length"
                        and isinstance(piped_type, (StringType, BytesType, ArrayType))
                    )
                )
            )
        ):
            return None
        stage._call = call
        return self._check_stage_as_call(expr, index, call, piped_type, env)

    @contextmanager
    def _function_context(
        self,
        return_type: Type,
        *,
        is_async: bool = False,
        is_main: bool = False,
    ) -> Iterator[None]:
        """Isolate return, propagation, loop, async and ownership state for a unit."""
        old_context = (
            self.current_return_type,
            self._lambda_return_types,
            self._lambda_propagations,
            self._lambda_capture_env,
            self._loop_depth,
            self._in_async_function,
            self._in_main_function,
            self._owned_names,
        )
        self.current_return_type = return_type
        self._lambda_return_types = None
        self._lambda_propagations = None
        self._lambda_capture_env = None
        self._loop_depth = 0
        self._in_async_function = is_async
        self._in_main_function = is_main
        self._owned_names = frozenset()
        try:
            yield
        finally:
            (
                self.current_return_type,
                self._lambda_return_types,
                self._lambda_propagations,
                self._lambda_capture_env,
                self._loop_depth,
                self._in_async_function,
                self._in_main_function,
                self._owned_names,
            ) = old_context

    def _check_lambda(self, expr: LambdaExpr, env: TypeEnv) -> Type:
        """Infer a lambda's own return/propagation contract in a fresh context."""
        with self._function_context(UnitType()):
            self._lambda_propagations = []
            self._lambda_capture_env = env
            function_type = self._check_lambda_body(expr, env)
            return_type = function_type.return_type
            substitutions: dict[str, Type] = {}
            for _expr, propagated in self._lambda_propagations:
                if isinstance(propagated, OptionType):
                    if not isinstance(return_type, OptionType):
                        self._error(
                            f"'?' on {propagated} requires enclosing lambda to "
                            f"return Option type, but it returns {return_type}",
                            expr.location,
                        )
                elif isinstance(propagated, ResultType):
                    if not isinstance(return_type, ResultType):
                        self._error(
                            f"'?' on {propagated} requires enclosing lambda to "
                            f"return Result type, but it returns {return_type}",
                            expr.location,
                        )
                    elif not self._types_compatible_with_subs(
                        return_type.err_type, propagated.err_type, substitutions
                    ):
                        self._error(
                            "Error type mismatch in '?': lambda returns "
                            + _mismatch(
                                return_type,
                                propagated.err_type,
                                "{} but '?' propagates {}",
                            ),
                            expr.location,
                        )
            return_type = self._apply_substitutions(return_type, substitutions)
            for propagate_expr, propagated in self._lambda_propagations:
                self._record_propagated_type(propagate_expr, propagated, return_type)
            expr._propagates = bool(self._lambda_propagations)
            return FuncType(
                function_type.param_types, return_type, function_type.effects
            )

    def _check_lambda_body(self, expr: LambdaExpr, env: TypeEnv) -> FuncType:
        lambda_env = env.child()
        effect_env = env.child()
        param_types: list[Type] = []

        expected = self._expected_function(expr)
        expected_params = expected.param_types if expected is not None else None
        for index, param in enumerate(expr.params):
            if param.name in lambda_env.bindings:
                self._error(
                    f"Duplicate parameter name '{param.name}'",
                    param.location,
                    ErrorCode.TYPE_DUPLICATE_DEFINITION,
                )
            if isinstance(param.param_type, InferredType):
                self._infer_lambda_param(param, expected_params, index)
            param_type = self._resolve_type(param.param_type)
            param._resolved_type = param_type
            param_types.append(param_type)
            lambda_env.bind(param.name, param_type)
            effect_env.bind(param.name, param_type)
            self._record_binding(param.name, param_type, param.location, lambda_env)

        if expr.block_body is not None:
            self._lambda_return_types = []
            for stmt in expr.block_body:
                self._check_statement(stmt, lambda_env)
            return_types = self._lambda_return_types
            self._lambda_return_types = None

            completes = not self._definitely_returns(expr.block_body)
            return_type: Type
            if not return_types:
                return_type = UnitType()
                if (
                    not completes
                    and expected is not None
                    and not self._has_type_vars(expected.return_type)
                ):
                    # A body that only panics fits any result, and a `?` in it
                    # must still fit that one. Without a known one it stays
                    # Unit, which leaves nothing to infer.
                    return_type = expected.return_type
            else:
                return_type = return_types[0][1]
                for count, (_, rt) in enumerate(return_types[1:], start=2):
                    if isinstance(return_type, NeverType):
                        return_type = rt
                        continue
                    if isinstance(rt, NeverType):
                        continue
                    merged_type = self._merge_branch(
                        return_type, rt, [value for value, _ in return_types[:count]]
                    )
                    if merged_type is None:
                        self._error(
                            _mismatch(
                                return_type,
                                rt,
                                "Inconsistent return types in block lambda: {} vs {}",
                            ),
                            expr.location,
                        )
                    else:
                        return_type = merged_type
                for value, _ in return_types:
                    if self._fits(value, return_type):
                        self._retype(value, return_type)
                if completes and isinstance(return_type, (UnitType, NeverType)):
                    return_type = UnitType()
                elif completes:
                    self._error(
                        "Block lambda may not return a value on all paths",
                        expr.location,
                    )

            # Proposal 0019, L5: the lambda is its own unit for masking.
            self._owned_names = self._record_unit_ownership(expr)
            with self._effect_inference(), self._effect_origins_paused():
                lambda_effects = self._infer_body_effects(expr.block_body, effect_env)
            function_type = FuncType(tuple(param_types), return_type, lambda_effects)
            # Inferred Float results must also widen each returning branch at
            # runtime, even when no surrounding function annotation is present.
            self._record_expected_runtime_type(expr, function_type)
            return function_type

        assert expr.body is not None
        body_type = self._check_expression(expr.body, lambda_env)
        self._owned_names = self._record_unit_ownership(expr)
        with self._effect_inference(), self._effect_origins_paused():
            lambda_effects = frozenset(self._infer_expr_effects(expr.body, effect_env))
        return FuncType(tuple(param_types), body_type, lambda_effects)

    def _infer_lambda_param(
        self,
        param: Parameter,
        expected_params: tuple[Type, ...] | None,
        index: int,
    ) -> None:
        """Give an unannotated lambda parameter the type its context expects."""
        annotation = param.param_type
        assert isinstance(annotation, InferredType)
        expected = (
            expected_params[index]
            if expected_params is not None and index < len(expected_params)
            else None
        )
        if expected is None or self._has_type_vars(expected):
            if annotation._inferred is None:
                if expected is None or isinstance(expected, TypeVar):
                    advice = f"; annotate it, as in `fn({param.name}: Int) -> ...`"
                else:
                    unknown: dict[str, Type] = {
                        variable.name: TypeVar("_")
                        for variable in type_facts(expected).variables
                    }
                    known = self._substitute_type_vars(expected, unknown)
                    advice = (
                        f", which gives only {known}; annotate it with a type in "
                        "place of each '_'"
                    )
                self._error(
                    f"Cannot infer the type of lambda parameter '{param.name}' "
                    f"from where the lambda is used{advice}",
                    param.location,
                    ErrorCode.TYPE_GENERIC_INFERENCE,
                )
                annotation._inferred = _ANY_TYPE
            return
        annotation._inferred = expected

    @staticmethod
    def _expected_function(value: LambdaExpr) -> FuncType | None:
        """The function type a lambda's place expects, if it can have it."""
        expected = value._context_type
        if isinstance(expected, FuncType) and len(expected.param_types) == len(
            value.params
        ):
            return expected
        return None

    def _needs_context(self, value: Expression, env: TypeEnv | None) -> bool:
        """A lambda with an unannotated parameter waits for its context.

        So do a function value that the context chooses (``_chosen_function``),
        and what gives one, as `Some(fn(x) -> x)` and `fn(a: Int) -> fn(b) ->
        a + b` do. *env* is the scope of *value*, if it has no names of its own.
        """
        if type(value) is Identifier:
            return env is not None and self._is_chosen_by_type(value, env)
        if type(value) not in _GIVING_EXPRS:
            return False
        if isinstance(value, LambdaExpr) and any(
            isinstance(param.param_type, InferredType) for param in value.params
        ):
            return True
        if isinstance(value, _NAMING_EXPRS):
            env = None
        return any(self._needs_context(part, env) for part in _made_from(value))

    def _is_chosen_by_type(
        self, value: Identifier, env: TypeEnv, expected: Type | None = None
    ) -> bool:
        """Whether *value* names several functions, by the type of an argument.

        With *expected*, the type of its place, only those that it allows count.
        """
        if value._written_name is not None:
            return True  # an earlier check chose one
        if value.name not in self.trait_methods and (
            value.name not in _overloaded_builtins()
        ):
            return False
        if not self._may_name_trait_method(value, env):
            counts = _overloaded_builtins().get(value.name, ())
            if isinstance(expected, FuncType):
                counts = {len(expected.param_types)}.intersection(counts)
            return bool(counts) and self._identifier_resolves_to_builtin(
                value.name, env
            )
        type_ = env.lookup(value.name)
        return not isinstance(type_, FuncType) or type_.param_types[:1] == (_SELF_TYPE,)

    def _awaited_types(
        self, value: Expression, expected: Type, env: TypeEnv | None
    ) -> Iterator[Type]:
        """The types that say what the waiting parts of *value* are.

        They are those of a lambda's unannotated parameters, and of the first
        argument of a function value.

        *expected* is the type of its place.
        """
        if isinstance(value, LambdaExpr) and isinstance(expected, FuncType):
            for param, type_ in zip(value.params, expected.param_types):
                if isinstance(param.param_type, InferredType):
                    yield type_
        elif isinstance(value, Identifier) and isinstance(expected, FuncType):
            yield from expected.param_types[:1]
        elif not any(True for _ in self._parts(value, expected)):
            yield expected  # a variable does not show the types of the parts
        if isinstance(value, _NAMING_EXPRS):
            env = None
        for part, type_ in self._parts(value, expected):
            if self._needs_context(part, env):
                yield from self._awaited_types(part, type_, env)

    def _arguments_in_order(
        self,
        slots: Sequence[tuple[Expression | None, Type]],
        result: Type,
        context: Type | None,
        subs: dict[str, Type],
        env: TypeEnv,
    ) -> Iterable[int]:
        """The order in which to check the arguments of a call.

        Each of *slots* is an argument and its parameter's type. An argument
        that needs no context comes first and binds what it can in *subs*; a
        lambda waits until its parameters are known, as in
        `apply(fn(x) -> x + 1, 2)`. What no argument decides comes from
        *context*, the type expected of the *result*: in
        `let all: List[Int] = xs.fold([], fn(acc, x) -> acc + x)` it is the
        element type of `[]`.
        """
        waiting = {
            index: (value, expected)
            for index, (value, expected) in enumerate(slots)
            if value is not None
            and (
                self._is_chosen_by_type(value, env, expected)
                if isinstance(value, Identifier)
                else self._needs_context(value, env)
            )
        }
        if not waiting:
            return range(len(slots))
        known = [index for index in range(len(slots)) if index not in waiting]
        return chain(known, self._waiting_order(waiting, result, context, subs, env))

    def _waiting_order(
        self,
        waiting: dict[int, tuple[Expression, Type]],
        result: Type,
        context: Type | None,
        subs: dict[str, Type],
        env: TypeEnv,
    ) -> Iterator[int]:
        """The order of the arguments that are *waiting* for their context."""
        while waiting:
            awaited = {
                index: [
                    variable.name
                    for type_ in self._awaited_types(
                        value, self._apply_substitutions(expected, subs), env
                    )
                    for variable in type_facts(type_).variables
                ]
                for index, (value, expected) in waiting.items()
            }
            ready = next((index for index in waiting if not awaited[index]), None)
            if ready is None and context is not None:
                found: dict[str, Type] = {}
                self._match_variables(
                    self._apply_substitutions(result, subs), context, found
                )
                context = None
                for name in set().union(*awaited.values()) & found.keys():
                    subs[name] = found[name]
                continue
            if ready is None:
                ready = next(iter(waiting))
            del waiting[ready]
            yield ready

    def _match_variables(
        self, open_type: Type, type_: Type, found: dict[str, Type]
    ) -> None:
        """Find what *type_* has where *open_type* has a type variable."""
        if isinstance(open_type, TypeVar):
            if not self._has_type_vars(type_) and (
                not open_type.numeric or _is_numeric(type_)
            ):
                found.setdefault(open_type.name, type_)
            return
        if (
            not self._has_type_vars(open_type)
            or type(open_type) is not type(type_)
            or getattr(open_type, "name", None) != getattr(type_, "name", None)
        ):
            return
        children, others = type_children(open_type), type_children(type_)
        if children is not None and others is not None:
            for child, other in zip(children[0], others[0]):
                self._match_variables(child, other, found)

    def _check_constructor_call(self, expr: ConstructorCall, env: TypeEnv) -> Type:
        """Type check a constructor call."""
        bound = self._constructors.get(expr.constructor)
        if bound is not None:
            type_info = bound.owner
            type_name = type_info.name
            ctor_name = bound.name
            if ctor_name != expr.constructor:
                expr._resolved_constructor = ctor_name
            fields = type_info.variants[ctor_name]
            expr._constructor_scope = type_info.json_constructor_scope
            expr._constructor_field_names = tuple(
                field_name for field_name, _ in fields
            )
            default_fields = {
                fname for cname, fname in type_info.field_defaults if cname == ctor_name
            }

            order: list[int] | None = None
            if expr.argument_names is not None and self._report_unknown_fields(
                expr,
                zip_longest(expr.argument_names, expr._argument_name_locations),
                [field_name for field_name, _ in fields],
                ErrorCode.TYPE_WRONG_ARITY,
            ):
                for arg in expr.arguments:
                    self._check_expression(arg, env)
                return _ANY_TYPE
            if expr.argument_names is not None or default_fields:
                try:
                    order = constructor_argument_order(
                        expr.constructor,
                        expr.argument_names
                        if expr.argument_names is not None
                        else [None] * len(expr.arguments),
                        [field_name for field_name, _ in fields],
                        default_fields=default_fields,
                    )
                except ValueError as exc:
                    self._error(str(exc), expr.location, ErrorCode.TYPE_WRONG_ARITY)
                    for arg in expr.arguments:
                        self._check_expression(arg, env)
                    return AnyType()
                expr.argument_order = order
            elif len(expr.arguments) != len(fields):
                self._error(
                    f"Constructor {expr.constructor} expects {len(fields)} arguments, got {len(expr.arguments)}",
                    expr.location,
                    ErrorCode.TYPE_WRONG_ARITY,
                )

            # Infer type parameters from arguments
            type_param_bindings: dict[str, Type] = {}
            has_never_arg = False
            mismatches: list[TypeError] = []
            field_slots: list[tuple[int, str, Type, Expression | None]] = []
            if order is not None:
                for i, (arg_idx, (field_name, field_type)) in enumerate(
                    zip(order, fields)
                ):
                    field_slots.append(
                        (
                            i,
                            field_name,
                            field_type,
                            None if arg_idx == -1 else expr.arguments[arg_idx],
                        )
                    )
            else:
                for i, (arg, (field_name, field_type)) in enumerate(
                    zip(expr.arguments, fields)
                ):
                    field_slots.append((i, field_name, field_type, arg))

            # The expected type decides first: a constructor call of type
            # `Box[Float]` has no other type, whatever its argument is.
            wanted = self._context_fields(expr, type_info, ctor_name)
            slots = [
                (field_arg, field_type if wanted is None else wanted[i])
                for i, _, field_type, field_arg in field_slots
            ]
            for index in self._arguments_in_order(
                slots, _UNIT_TYPE, None, type_param_bindings, env
            ):
                i, field_name, field_type, field_arg = field_slots[index]
                if field_arg is None:
                    default_expr = type_info.field_defaults.get((ctor_name, field_name))
                    default_type = (
                        getattr(default_expr, "_resolved_type", None)
                        if default_expr is not None
                        else None
                    )
                    if isinstance(default_type, Type) and self._has_type_vars(
                        field_type
                    ):
                        self._types_compatible_with_subs(
                            field_type, default_type, type_param_bindings
                        )
                    continue
                arg_type = self._check_as(
                    field_arg,
                    self._apply_substitutions(slots[index][1], type_param_bindings),
                    env,
                )
                has_never_arg = has_never_arg or isinstance(arg_type, NeverType)
                if self._has_type_vars(arg_type):
                    # Rename the argument's own type variables so they cannot
                    # collide with the constructor's parameters. Inference
                    # placeholders (a nullary constructor's or an empty
                    # literal's ``__fresh_`` variables) are already unique, and
                    # renaming them would turn them into rigid variables:
                    # ``Node(Leaf, 1, Leaf)`` for an invariant ``Tree[T]``
                    # must let ``Leaf``'s placeholder unify with ``T``.
                    arg_type = self._freshen_type_vars(
                        arg_type,
                        f"__ctor_arg{i}_",
                        self._placeholder_identity_mapping(arg_type),
                    )

                if self._has_type_vars(field_type):
                    if not self._types_compatible_with_subs(
                        field_type, arg_type, type_param_bindings
                    ):
                        expected_type = self._apply_substitutions(
                            field_type, type_param_bindings
                        )
                        mismatches.append(
                            self._error(
                                f"Constructor argument {i + 1} type mismatch: "
                                f"{_mismatch(expected_type, arg_type)}"
                                + self._lambda_effect_cause(
                                    expected_type, arg_type, field_arg, env
                                ),
                                field_arg.location,
                            )
                        )
                elif not self._types_strictly_compatible(field_type, arg_type):
                    self._error(
                        f"Constructor argument {i + 1} type mismatch: "
                        f"{_mismatch(field_type, arg_type)}"
                        + self._lambda_effect_cause(
                            field_type, arg_type, field_arg, env
                        ),
                        field_arg.location,
                    )
                self._record_expected_runtime_type(
                    field_arg,
                    self._apply_substitutions(field_type, type_param_bindings),
                )

            if has_never_arg:
                return NeverType()

            # Type parameters that weren't bound from arguments (phantom
            # params, constructors with zero positional args, etc.) get a
            # fresh TypeVar rather than AnyType. A fresh TypeVar still lets
            # later unification at a call/assignment site bind it, but unlike
            # AnyType it does not silently coerce to an unrelated concrete
            # type downstream. Mirrors the nullary-constructor path in
            # ``_check_type_identifier`` and the empty-list path in
            # ``_check_list_literal``.
            def _bind_or_fresh(param: str) -> Type:
                bound = type_param_bindings.get(param)
                if bound is None:
                    return self._fresh_type_var(param)
                # A parameter bound to a placeholder that a later argument
                # resolved (``T = __fresh_T_1 = Int``) reports the resolution.
                return self._apply_substitutions(bound, type_param_bindings)

            made: Type
            if type_name == "Option":
                made = OptionType(_bind_or_fresh("T"))
            elif type_name == "Result":
                made = ResultType(_bind_or_fresh("T"), _bind_or_fresh("E"))
            else:
                # Return type with inferred type parameters
                made = UserType(
                    type_name,
                    tuple(_bind_or_fresh(param) for param in type_info.type_params),
                    type_info.json_constructor_scope,
                )
            return self._as_expected(expr, made, mismatches) if mismatches else made

        errors_before = len(self.errors)
        argument_types = self._argument_types(
            [CallArg(name=None, value=argument) for argument in expr.arguments], env
        )
        if self._is_lost(expr.constructor):
            return _ANY_TYPE
        argument_errors = self.errors[errors_before:]
        del self.errors[errors_before:]
        hint = ""
        fixes: tuple[Fix, ...] = ()
        if (
            _conversion_target(expr.constructor) is not None
            and len(expr.arguments) == 1
            and not any(expr.argument_names or ())
        ):
            # `String(x)`, `Int(s)`, `Float(n)` (JavaScript, Kotlin, Swift).
            hint, fixes = self._conversion_hint(
                expr.constructor, argument_types[0], expr.location
            )
        if not hint:
            hint, fixes = self._missing_import_hint(expr.constructor, constructor=True)
        if not hint:
            hint, fixes = _rename_fixes(
                expr.constructor, self._all_constructors(), expr.location
            )
        self._error(
            f"Unknown constructor: {expr.constructor}{'.' if hint else ''}{hint}",
            expr.location,
            ErrorCode.TYPE_MISMATCH,
            fixes,
        )
        self.errors.extend(argument_errors)
        return AnyType()

    def _context_fields(
        self, expr: ConstructorCall, type_info: TypeDefInfo, constructor: str
    ) -> list[Type] | None:
        """The field types that the place of a constructor call expects.

        Type variables of the place are not those of the constructor's type.
        """
        context = expr._context_type
        known = None if context is None else self._constructed_type(context)
        if known is None or known[0] is not type_info:
            return None
        type_arguments = {
            name: self._freshen_type_vars(type_, "__context_")
            for name, type_ in known[1].items()
            if not isinstance(type_, TypeVar)
        }
        return [
            self._substitute_type_vars(type_, type_arguments)
            for _, type_ in type_info.variants[constructor]
        ]

    def _check_tuple_expr(self, expr: TupleExpr, env: TypeEnv) -> Type:
        """Type check a tuple expression."""
        if not expr.elements:
            return UnitType()

        context = expr._context_type
        if isinstance(context, TupleType) and len(context.element_types) == len(
            expr.elements
        ):
            elem_types = self._check_tuple_elements(expr, context, env)
        else:
            elem_types = [self._check_expression(e, env) for e in expr.elements]
        if any(isinstance(t, NeverType) for t in elem_types):
            return NeverType()
        if sum(map(self._has_type_vars, elem_types)) > 1:
            # As in a call, two elements' variables are not the same one.
            elem_types = [
                self._freshen_type_vars(
                    t, f"__arg{i}_", self._placeholder_identity_mapping(t)
                )
                for i, t in enumerate(elem_types)
            ]
        return TupleType(tuple(elem_types))

    def _check_tuple_elements(
        self, expr: TupleExpr, context: TupleType, env: TypeEnv
    ) -> list[Type]:
        """Check the elements of a tuple whose place expects *context*.

        A type variable there, as in an example of a generic function, is
        what an element before says, as in a call.
        """
        types = list(context.element_types)
        slots = list(zip(expr.elements, types))
        subs: dict[str, Type] = {}
        for index in self._arguments_in_order(slots, _UNIT_TYPE, None, subs, env):
            element, wanted = slots[index]
            types[index] = self._check_as(
                element, self._apply_substitutions(wanted, subs), env
            )
            self._match_variables(wanted, types[index], subs)
        return types

    def _check_match_expr(self, expr: MatchExpr, env: TypeEnv) -> Type:
        """Type check a match expression."""
        scrutinee_type = self._check_scrutinee(expr, env)
        if expr.from_if and not isinstance(scrutinee_type, (BoolType, AnyType)):
            if not isinstance(scrutinee_type, NeverType):
                self._error(
                    f"If condition must be Bool, got {scrutinee_type}",
                    expr.scrutinee.location,
                )
            scrutinee_type = _BOOL_TYPE

        errors_before = len(self.errors)
        result_type: Type | None = None
        values: list[Expression] = []
        mismatches = []
        for arm in expr.arms:
            arm_env = env.child()
            if not self._reject_duplicate_bindings(arm.pattern, arm_env):
                self._check_pattern(arm.pattern, scrutinee_type, arm_env, arm.location)

            if arm.guard is not None:
                guard_type = self._check_expression(arm.guard, arm_env)
                guard_type = self._await_result(arm.guard, guard_type, alone=True)
                if not self._usable_as(guard_type, BoolType):
                    if expr.from_if:
                        what, location = "If condition", arm.guard.location
                    else:
                        what, location = "Match guard", arm.location
                    self._error(f"{what} must be Bool, got {guard_type}", location)

            # Parser-produced match expressions lower each arm expression to
            # exactly one ReturnStatement. Reject malformed constructed ASTs
            # instead of silently ignoring statements.
            if len(arm.body) != 1 or not isinstance(arm.body[0], ReturnStatement):
                self._error(
                    "Match expression arm body must be exactly one return statement",
                    arm.location,
                )
                continue

            return_stmt = arm.body[0]
            arm_type = self._check_expression(return_stmt.value, arm_env)
            values.append(return_stmt.value)
            if result_type is None or isinstance(result_type, NeverType):
                result_type = arm_type
            elif isinstance(arm_type, NeverType):
                continue
            else:
                merged_type = self._merge_branch(result_type, arm_type, values)
                if merged_type is None:
                    what = (
                        "If branch" if expr.from_if or expr.from_if_let else "Match arm"
                    )
                    mismatches.append(
                        self._error(
                            f"{what} type mismatch: {_mismatch(result_type, arm_type)}",
                            arm.location,
                        )
                    )
                else:
                    result_type = merged_type

        if not self._pattern_mismatch_since(errors_before):
            self._check_pattern_exhaustiveness(scrutinee_type, expr)
            if not expr.from_if:
                self._note_unreachable_arms(expr, scrutinee_type, env)

        if result_type is not None:
            # An arm merged by widening (`Ok(1)` beside `Ok(2.5)`) must build
            # the merged type at runtime too, or Python keeps the Int (#134).
            for value in values:
                if self._fits(value, result_type):
                    self._retype(value, result_type)
            self._record_expected_runtime_type(expr, result_type)
            if mismatches:
                result_type = self._as_expected(expr, result_type, mismatches)

        return result_type if result_type else AnyType()

    def _merge_branch(
        self, result: Type, type_: Type, values: Sequence[Expression]
    ) -> Type | None:
        """The type of a value that *values*, of *result* and *type_*, give.

        The last of *values* has *type_*. None if one of them cannot have the
        common type: a variable that holds an `Array[Int]` is no `Array[Float]`.
        """
        merged = self._merged_type(result, type_)
        if merged is None or not self._fits(values[-1], merged):
            return None
        if merged is not result and not all(
            self._fits(value, merged) for value in values
        ):
            return None
        return merged

    def _merged_type(self, left: Type, right: Type) -> Type | None:
        """The order-independent type of a value that is *left* or *right*.

        Arms that build different variants of one generic type each leave the
        other parameter as an inference placeholder: `Err("zero")` is
        `Result[_, String]` and `Ok(n)` is `Result[Int, _]`. Each placeholder
        is filled from the other arm, as in a list literal (#134).
        """
        if self._types_strictly_compatible(left, right):
            return left
        if self._types_strictly_compatible(right, left):
            return right
        return self._instantiated_beside(left, right) or self._joined(left, right)

    def _instantiated_beside(self, left: Type, right: Type) -> Type | None:
        """The type of a generic function value beside a function value.

        ``show: (T) -> Int with io`` beside ``fn(x: X) -> 1`` is used as an
        ``(X) -> Int with io``, which is a type of the other one as well.
        """
        if self._has_type_vars(right):
            left, right = right, left
        if (
            not isinstance(left, FuncType)
            or not isinstance(right, FuncType)
            or not self._has_type_vars(left)
            or self._has_type_vars(right)
        ):
            return None
        joined = dataclasses.replace(right, effects=left.effects | right.effects)
        return joined if self._types_strictly_compatible(joined, left) else None

    def _common_arm_type(self, left: Type, right: Type) -> Type | None:
        if self._types_strictly_compatible(left, right):
            return left
        if self._types_strictly_compatible(right, left):
            return right
        return None

    def _bind_pattern_effect_env(
        self,
        pattern: Pattern,
        expected_type: Type,
        env: TypeEnv,
        *,
        mutable: bool = False,
    ) -> None:
        """Bind pattern variables for effect inference after typechecking succeeds."""
        if isinstance(pattern, WildcardPattern):
            return
        if isinstance(pattern, VariablePattern):
            env.bind(pattern.name, expected_type, mutable=mutable)
            return
        if isinstance(pattern, LiteralPattern):
            return
        if isinstance(pattern, RestPattern):
            if pattern.name is not None:
                env.bind(pattern.name, expected_type, mutable=mutable)
            return
        if isinstance(pattern, ListPattern):
            if not isinstance(expected_type, ListType):
                return
            for elem_pattern in pattern.elements:
                if isinstance(elem_pattern, RestPattern):
                    if elem_pattern.name is not None:
                        env.bind(elem_pattern.name, expected_type, mutable=mutable)
                else:
                    self._bind_pattern_effect_env(
                        elem_pattern,
                        expected_type.element_type,
                        env,
                        mutable=mutable,
                    )
            return
        if isinstance(pattern, TuplePattern):
            if not isinstance(expected_type, TupleType):
                return
            for elem_pattern, elem_type in zip(
                pattern.elements, expected_type.element_types
            ):
                self._bind_pattern_effect_env(
                    elem_pattern, elem_type, env, mutable=mutable
                )
            return
        if not isinstance(pattern, ConstructorPattern):
            return

        type_info: TypeDefInfo | None = None
        if isinstance(expected_type, UserType):
            type_info = self._user_type_info(expected_type)
        elif isinstance(expected_type, OptionType):
            type_info = self.type_defs.get("Option")
        elif isinstance(expected_type, ResultType):
            type_info = self.type_defs.get("Result")

        ctor_name = pattern._resolved_constructor or pattern.constructor
        if type_info is None or ctor_name not in type_info.variants:
            return

        type_param_map: dict[str, Type] = {}
        if isinstance(expected_type, OptionType) and type_info.type_params:
            type_param_map["T"] = expected_type.value_type
        elif isinstance(expected_type, ResultType) and type_info.type_params:
            type_param_map["T"] = expected_type.ok_type
            type_param_map["E"] = expected_type.err_type
        elif isinstance(expected_type, UserType) and expected_type.type_args:
            for param, arg in zip(type_info.type_params, expected_type.type_args):
                type_param_map[param] = arg

        fields = type_info.variants[ctor_name]
        for subpat, (_field_name, field_type) in zip(pattern.subpatterns, fields):
            self._bind_pattern_effect_env(
                subpat,
                self._substitute_type_vars(field_type, type_param_map),
                env,
                mutable=mutable,
            )

    def _pattern_constructor(
        self, pattern: ConstructorPattern, type_info: TypeDefInfo
    ) -> tuple[str, bool]:
        """The constructor of *type_info* that *pattern* names, and whether the
        name means that constructor in expressions too.

        A type's own constructor names can be matched without importing them:
        the scrutinee's type settles which constructors they are.
        """
        bound = self._constructors.get(pattern.constructor)
        if bound is not None and _same_type_def(bound.owner, type_info):
            return bound.name, True
        return pattern.constructor, False

    def _bind_untyped_names(
        self, pattern: Pattern, env: TypeEnv, *, mutable: bool
    ) -> None:
        """Bind the names of a pattern whose types an error leaves unknown.

        The names still exist, so their uses do not add "Undefined variable"
        errors (or a rename fix) to that one.
        """
        for name in sorted(pattern_bound_names(pattern)):
            self._bind_local(name, _ANY_TYPE, env, pattern.location, mutable=mutable)

    def _pattern_mismatch(
        self, message: str, pattern: Pattern, expected_type: Type
    ) -> None:
        """Report a pattern that no value of *expected_type* has the form of."""
        error = self._error(message, pattern.location, ErrorCode.TYPE_PATTERN_MISMATCH)
        if isinstance(expected_type, TypeVar):
            self._open_pattern_errors.append((error, expected_type.name))

    def _check_pattern(
        self,
        pattern: Pattern,
        expected_type: Type,
        env: TypeEnv,
        location: SourceLocation,
        *,
        mutable: bool = False,
    ) -> None:
        """Type check a pattern and bind variables."""
        if isinstance(pattern, WildcardPattern):
            pass
        elif isinstance(pattern, VariablePattern):
            self._bind_local(
                pattern.name, expected_type, env, pattern.location, mutable=mutable
            )
        elif isinstance(pattern, LiteralPattern):
            literal_type = self._literal_type(pattern.value)
            if not self._types_strictly_compatible(expected_type, literal_type):
                self._pattern_mismatch(
                    f"Pattern type mismatch: {_mismatch(expected_type, literal_type)}",
                    pattern,
                    expected_type,
                )
        elif isinstance(pattern, ConstructorPattern):
            type_name: str | None = None
            type_info: TypeDefInfo | None = None

            if isinstance(expected_type, UserType):
                type_name = expected_type.name
                type_info = self._user_type_info(expected_type)
            elif isinstance(expected_type, OptionType):
                type_name = "Option"
                type_info = self.type_defs.get(type_name)
            elif isinstance(expected_type, ResultType):
                type_name = "Result"
                type_info = self.type_defs.get(type_name)

            if self._already_reported(expected_type):
                self._bind_untyped_names(pattern, env, mutable=mutable)
                return
            if type_info is None:
                self._pattern_mismatch(
                    f"Constructor pattern {pattern.constructor} is not valid for type {expected_type}",
                    pattern,
                    expected_type,
                )
                self._bind_untyped_names(pattern, env, mutable=mutable)
                return

            ctor_name, in_scope = self._pattern_constructor(pattern, type_info)
            if ctor_name != pattern.constructor:
                pattern._resolved_constructor = ctor_name
            pattern._constructor_not_in_scope = not in_scope
            if ctor_name not in type_info.variants:
                hint, fixes = _rename_fixes(
                    pattern.constructor,
                    [name for name in type_info.variants if name in self._constructors],
                    pattern.location,
                    operation=False,
                )
                self._error(
                    f"Constructor {pattern.constructor} does not belong to type "
                    f"{type_name}; its constructors are: "
                    f"{', '.join(type_info.variants)}{'.' + hint if fixes else ''}",
                    pattern.location,
                    ErrorCode.TYPE_PATTERN_MISMATCH,
                    fixes,
                )
                self._bind_untyped_names(pattern, env, mutable=mutable)
                return

            # Build type parameter substitution map
            type_param_map: dict[str, Type] = {}
            if isinstance(expected_type, OptionType) and type_info.type_params:
                type_param_map["T"] = expected_type.value_type
            elif isinstance(expected_type, ResultType) and type_info.type_params:
                type_param_map["T"] = expected_type.ok_type
                type_param_map["E"] = expected_type.err_type
            elif isinstance(expected_type, UserType) and expected_type.type_args:
                for param, arg in zip(type_info.type_params, expected_type.type_args):
                    type_param_map[param] = arg

            fields = type_info.variants[ctor_name]
            pattern._constructor_field_names = tuple(name for name, _type in fields)
            if pattern.field_names is not None and not self._order_named_fields(
                pattern, [name for name, _type in fields]
            ):
                self._bind_untyped_names(pattern, env, mutable=mutable)
                return
            if len(pattern.subpatterns) != len(fields):
                self._error(
                    f"Constructor {pattern.constructor} expects {len(fields)} fields, got {len(pattern.subpatterns)}",
                    pattern.location,
                    ErrorCode.TYPE_PATTERN_MISMATCH,
                )
            for subpat, (_field_name, field_type) in zip(pattern.subpatterns, fields):
                resolved = self._substitute_type_vars(field_type, type_param_map)
                self._check_pattern(
                    subpat, resolved, env, pattern.location, mutable=mutable
                )
            for subpat in pattern.subpatterns[len(fields) :]:
                self._bind_untyped_names(subpat, env, mutable=mutable)
        elif isinstance(pattern, ListPattern):
            if isinstance(expected_type, ListType):
                for elem_pattern in pattern.elements:
                    if isinstance(elem_pattern, RestPattern):
                        # Rest pattern binds to List[T]
                        if elem_pattern.name is not None:
                            self._bind_local(
                                elem_pattern.name,
                                expected_type,
                                env,
                                elem_pattern.location,
                                mutable=mutable,
                            )
                    else:
                        self._check_pattern(
                            elem_pattern,
                            expected_type.element_type,
                            env,
                            pattern.location,
                            mutable=mutable,
                        )
            else:
                if not self._already_reported(expected_type):
                    self._pattern_mismatch(
                        f"List pattern used with non-list type: {expected_type}",
                        pattern,
                        expected_type,
                    )
                self._bind_untyped_names(pattern, env, mutable=mutable)
        elif isinstance(pattern, TuplePattern):
            if isinstance(expected_type, TupleType):
                if len(pattern.elements) != len(expected_type.element_types):
                    self._error(
                        f"Tuple pattern expects {len(expected_type.element_types)} "
                        f"elements, got {len(pattern.elements)}",
                        pattern.location,
                        ErrorCode.TYPE_PATTERN_MISMATCH,
                    )
                for elem_pattern, elem_type in zip(
                    pattern.elements, expected_type.element_types
                ):
                    self._check_pattern(
                        elem_pattern, elem_type, env, pattern.location, mutable=mutable
                    )
                for elem_pattern in pattern.elements[
                    len(expected_type.element_types) :
                ]:
                    self._bind_untyped_names(elem_pattern, env, mutable=mutable)
            else:
                # Any is a value that already failed to check (such as the
                # element of `for (a, b) in 5`), reported where it failed.
                if not isinstance(expected_type, AnyType):
                    self._pattern_mismatch(
                        f"Tuple pattern used with non-tuple type: {expected_type}",
                        pattern,
                        expected_type,
                    )
                self._bind_untyped_names(pattern, env, mutable=mutable)
        elif isinstance(pattern, RestPattern):
            # Rest pattern at top level (shouldn't happen, but handle gracefully)
            if pattern.name is not None:
                self._bind_local(
                    pattern.name, expected_type, env, pattern.location, mutable=mutable
                )

    def _literal_type(self, value) -> Type:
        """Get the type of a literal value."""
        if isinstance(value, bool):
            return BoolType()
        elif isinstance(value, int):
            return IntType()
        elif isinstance(value, float):
            return FloatType()
        elif isinstance(value, str):
            return StringType()
        return AnyType()

    def _resolve_type(
        self, type_annot: TypeAnnotation, type_params: list[str] | None = None
    ) -> Type:
        """Resolve a type annotation to an internal type.

        One that is not a type is reported and has the error type, so the rest
        of the program is checked too.
        """
        if isinstance(type_annot, InferredType):
            # Filled in by the check that inferred it; unknown until then.
            inferred = type_annot._inferred
            return inferred if isinstance(inferred, Type) else _ANY_TYPE
        cache_key = (
            id(type_annot),
            tuple(type_params) if type_params is not None else (),
            tuple(self._rigid_type_params),
        )
        cached = self._resolved_type_cache.get(cache_key)
        if cached is not None:
            return cached
        errors_before = len(self.errors)
        try:
            resolved = self._bounded_type(
                self._resolve_known_type(type_annot, type_params or [], cache_key),
                type_annot.location,
            )
        except TypeError as error:
            self.errors.append(error)
            resolved = _ANY_TYPE
        if len(self.errors) > errors_before:
            # A later use has to report it again: a quiet check drops errors.
            self._resolved_type_cache.pop(cache_key, None)
        return resolved

    def _resolve_known_type(
        self,
        type_annot: TypeAnnotation,
        type_params: list[str],
        cache_key: tuple[int, tuple[str, ...], tuple[str, ...]],
    ) -> Type:
        """Resolve a type annotation, or raise when it names no type."""

        if isinstance(type_annot, SimpleType):
            name = type_annot.name

            # Check if it's a type parameter
            if name in type_params:
                if type_annot.type_params:
                    raise TypeError(
                        f"Type parameter '{name}' does not take type arguments",
                        type_annot.location,
                    )
                resolved: Type = TypeVar(name)
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            if name in self._rigid_type_params:
                if type_annot.type_params:
                    raise TypeError(
                        f"Type parameter '{name}' does not take type arguments",
                        type_annot.location,
                    )
                resolved = TypeParam(name, self._rigid_type_params[name])
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            if name == "Self":
                if self._trait_self_type_depth == 0:
                    raise TypeError(
                        "Type 'Self' is only valid in trait method signatures",
                        type_annot.location,
                    )
                if type_annot.type_params:
                    raise TypeError(
                        "Type 'Self' does not take type parameters",
                        type_annot.location,
                    )
                resolved = UserType("Self")
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            # Built-in types
            if name in _BUILTIN_SIMPLE_TYPES:
                if type_annot.type_params:
                    raise TypeError(
                        f"Type '{name}' does not take type parameters",
                        type_annot.location,
                    )
                resolved = _BUILTIN_SIMPLE_TYPES[name]
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            # Parameterized built-in types
            builtin_arity = _PARAMETERIZED_BUILTIN_ARITY.get(name)
            if (
                builtin_arity is not None
                and len(type_annot.type_params) != builtin_arity
            ):
                self._raise_type_arity_error(
                    name,
                    builtin_arity,
                    len(type_annot.type_params),
                    type_annot.location,
                )
            if name == "List" and len(type_annot.type_params) == 1:
                elem_type = self._resolve_type(type_annot.type_params[0], type_params)
                resolved = ListType(elem_type)
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Array" and len(type_annot.type_params) == 1:
                elem_type = self._resolve_type(type_annot.type_params[0], type_params)
                resolved = ArrayType(elem_type)
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Option" and len(type_annot.type_params) == 1:
                value_type = self._resolve_type(type_annot.type_params[0], type_params)
                resolved = OptionType(value_type)
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Result" and len(type_annot.type_params) == 2:
                ok_type = self._resolve_type(type_annot.type_params[0], type_params)
                err_type = self._resolve_type(type_annot.type_params[1], type_params)
                resolved = ResultType(ok_type, err_type)
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Map" and len(type_annot.type_params) == 2:
                key_type = self._resolve_type(type_annot.type_params[0], type_params)
                value_type = self._resolve_type(type_annot.type_params[1], type_params)
                resolved = MapType(key_type, value_type)
                self._validate_hashable_key_type(
                    "Map", "key", key_type, type_annot.location
                )
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "MutableMap" and len(type_annot.type_params) == 2:
                key_type = self._resolve_type(type_annot.type_params[0], type_params)
                value_type = self._resolve_type(type_annot.type_params[1], type_params)
                resolved = MutableMapType(key_type, value_type)
                self._validate_hashable_key_type(
                    "MutableMap", "key", key_type, type_annot.location
                )
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Vec" and len(type_annot.type_params) == 1:
                elem_type = self._resolve_type(type_annot.type_params[0], type_params)
                resolved = VecType(elem_type)
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Set" and len(type_annot.type_params) == 1:
                elem_type = self._resolve_type(type_annot.type_params[0], type_params)
                resolved = SetType(elem_type)
                self._validate_hashable_key_type(
                    "Set", "element", elem_type, type_annot.location
                )
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if name == "Async" and len(type_annot.type_params) == 1:
                result_type = self._resolve_type(type_annot.type_params[0], type_params)
                resolved = AsyncType(result_type)
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            # Tuple types.  The parser desugars ``(T1, T2, ...)`` to the
            # canonical name ``Tuple``; there is no ``Tuple2`` / ``Tuple3``
            # surface.  Using ``startswith`` previously let a
            # user-defined type such as ``TupleFoo[T]`` be silently
            # classified as a builtin tuple — F-0033 in #665.  Require
            # an exact match on the canonical name.
            if name == "Tuple" and type_annot.type_params:
                elem_types = tuple(
                    self._resolve_type(t, type_params) for t in type_annot.type_params
                )
                resolved = TupleType(elem_types)
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            # Type aliases — resolve transparently
            if name in self.type_aliases:
                if name in self._resolving_aliases:
                    raise TypeError(
                        f"Recursive type alias '{name}'",
                        type_annot.location,
                    )
                alias_params, alias_target = self.type_aliases[name]
                if alias_params:
                    if not type_annot.type_params:
                        raise TypeError(
                            f"Type alias '{name}' expects "
                            f"{len(alias_params)} type parameter(s) "
                            f"but none were provided",
                            type_annot.location,
                            ErrorCode.TYPE_WRONG_ARITY,
                        )
                    if len(alias_params) != len(type_annot.type_params):
                        raise TypeError(
                            f"Type alias '{name}' expects "
                            f"{len(alias_params)} type parameter(s) "
                            f"but got {len(type_annot.type_params)}",
                            type_annot.location,
                            ErrorCode.TYPE_WRONG_ARITY,
                        )
                    # The arguments belong to the use, not to the definition,
                    # so they may name the alias again: `Pair[Pair[Int]]`.
                    subs = {
                        param: self._resolve_type(arg, type_params)
                        for param, arg in zip(alias_params, type_annot.type_params)
                    }
                    resolved = self._substitute_type_vars(
                        self._resolve_alias_target(name, alias_params, alias_target),
                        subs,
                    )
                else:
                    resolved = self._resolve_alias_target(
                        name, alias_params, alias_target
                    )
                self._validate_keyed_collection_type(resolved, type_annot.location)
                self._resolved_type_cache[cache_key] = resolved
                return resolved

            # User-defined types
            declared_type = self._declared_user_type(name)
            if declared_type is not None:
                declared_type_params, definition_scope = declared_type
                if len(type_annot.type_params) != len(declared_type_params):
                    self._raise_type_arity_error(
                        name,
                        len(declared_type_params),
                        len(type_annot.type_params),
                        type_annot.location,
                    )
                type_args = tuple(
                    self._resolve_type(t, type_params) for t in type_annot.type_params
                )
                resolved = UserType(name, type_args, definition_scope)
                self._resolved_type_cache[cache_key] = resolved
                return resolved
            if self._is_lost(name):
                return _ANY_TYPE

            known_types = (
                set(_BUILTIN_SIMPLE_TYPES)
                | set(_PARAMETERIZED_BUILTIN_ARITY)
                | set(self.type_aliases)
                | set(self.type_defs)
            )
            for declared in self._declared_user_types:
                known_types.update(declared)
            if name in _FOREIGN_TYPE_HINTS:
                # `Integer`, `Boolean`, `HashMap` (Java, C#, Python, Rust).
                replacement, hint = _FOREIGN_TYPE_HINTS[name]
                fixes: tuple[Fix, ...] = (
                    (replace_fix(type_annot.location, name, replacement),)
                    if replacement and type_annot.location is not None
                    else ()
                )
                hint = " " + hint
            else:
                hint, fixes = self._missing_import_hint(name, constructor=False)
                if not hint:
                    hint, fixes = _rename_fixes(name, known_types, type_annot.location)
            raise TypeError(
                f"Unknown type: '{name}'{'.' if hint else ''}{hint}",
                type_annot.location,
                ErrorCode.TYPE_UNDEFINED_TYPE,
                fixes,
            )

        elif isinstance(type_annot, FunctionType):
            param_types = tuple(
                self._resolve_type(t, type_params) for t in type_annot.param_types
            )
            return_type = self._resolve_type(type_annot.return_type, type_params)
            effects = (
                frozenset(type_annot.effects) if type_annot.effects else frozenset()
            )
            resolved = FuncType(param_types, return_type, effects)
            self._resolved_type_cache[cache_key] = resolved
            return resolved

        self._resolved_type_cache[cache_key] = _ANY_TYPE
        return _ANY_TYPE

    def _resolve_alias_target(
        self, name: str, alias_params: list[str], target: TypeAnnotation | Type
    ) -> Type:
        """Resolve what alias *name* stands for, in the scope of its definition."""
        if isinstance(target, Type):
            return target
        previous = self._rigid_type_params
        self._rigid_type_params = {}
        self._resolving_aliases.add(name)
        try:
            return self._resolve_type(target, alias_params)
        finally:
            self._resolving_aliases.discard(name)
            self._rigid_type_params = previous

    def _substitute_type_vars(self, t: Type, subs: dict[str, Type]) -> Type:
        """Replace TypeVars in a type according to a substitution map."""
        if not subs or not self._has_type_vars(t):
            return t
        if isinstance(t, TypeVar):
            return subs.get(t.name, t)
        return map_type(t, lambda c: self._substitute_type_vars(c, subs))

    def _types_compatible(self, expected: Type, actual: Type) -> bool:
        """Call-site compatibility, allowing TypeVars to behave as wildcards."""
        return self._types_structurally_compatible(
            expected, actual, allow_typevar_wildcards=True
        )

    def _types_strictly_compatible(self, expected: Type, actual: Type) -> bool:
        """Compatibility for declarations/returns/assignments without TypeVar wildcards."""
        if self._types_structurally_compatible(
            expected, actual, allow_typevar_wildcards=False
        ):
            return True

        # Declarations and return annotations should still accept valid
        # monomorphic instantiations of polymorphic values, such as:
        #   let f: (Int) -> String = to_string
        if self._has_type_vars(actual) and not self._has_type_vars(expected):
            return self._types_compatible_with_subs(
                expected,
                self._freshen_type_vars(actual, "__actual_"),
                {},
            )

        return False

    @staticmethod
    def _effects_fit(expected: FuncType, actual: FuncType) -> bool:
        """Whether *actual* performs no effect that *expected* does not.

        A polymorphic function also has its callback's effects, which a caller
        through a polymorphic expected type is charged for anyway.
        """
        effects = actual.effects
        if actual.effect_polymorphic and not expected.effect_polymorphic:
            effects = effects.union(
                *(
                    param.effects
                    for param in expected.param_types
                    if isinstance(param, FuncType)
                )
            )
        return effects <= expected.effects

    def _types_structurally_compatible(
        self,
        expected: Type,
        actual: Type,
        *,
        allow_typevar_wildcards: bool,
        in_recovery: bool = True,
        mutual: bool = False,
    ) -> bool:
        """Structural type compatibility with configurable TypeVar handling.

        With ``mutual``, each type must also fit where the other is expected.

        ``in_recovery`` controls whether ``AnyType`` is treated as universally
        compatible.  The current default (``True``) preserves the long-standing
        cascade-suppression behaviour — an expression that already produced a
        diagnostic and fell back to ``AnyType`` does not generate a second
        error on downstream checks.  A future hardening pass can tighten this
        by passing ``in_recovery=False`` at strategic call sites.  Introducing
        the flag here (and in ``_types_compatible_with_subs``) gives that work
        a single gated seam rather than having to audit every producer.
        """
        if expected is actual and (in_recovery or not self._contains_any(expected)):
            return True
        if type(expected) is UserType and not expected.type_args and expected == actual:
            return True
        if isinstance(expected, AnyType) or isinstance(actual, AnyType):
            return in_recovery
        # NeverType (bottom) is assignable to any type — a divergent
        # expression can appear wherever a value is expected.
        if isinstance(actual, NeverType) and not mutual:
            return True
        if isinstance(expected, TypeVar) or isinstance(actual, TypeVar):
            if allow_typevar_wildcards:
                return True
            return bool(expected == actual)
        # A rigid type parameter is opaque: it is compatible only with itself.
        if isinstance(expected, TypeParam) or isinstance(actual, TypeParam):
            return bool(expected == actual)

        def matches(expected_inner: Type, actual_inner: Type) -> bool:
            return self._types_structurally_compatible(
                expected_inner,
                actual_inner,
                allow_typevar_wildcards=allow_typevar_wildcards,
                in_recovery=in_recovery,
                mutual=mutual,
            )

        def matches_invariant(expected_inner: Type, actual_inner: Type) -> bool:
            """Mutual compatibility check for mutable-container element
            types, where covariant Int→Float promotion would be unsound
            (the same slot is used for reads and writes).
            """
            return self._types_structurally_compatible(
                expected_inner,
                actual_inner,
                allow_typevar_wildcards=allow_typevar_wildcards,
                in_recovery=in_recovery,
                mutual=True,
            )

        # Same type class
        if type(expected) != type(actual):
            # Int/Float coercion
            return (
                isinstance(expected, FloatType)
                and isinstance(actual, IntType)
                and not mutual
            )

        # Recursive checks for compound types
        if isinstance(expected, ListType) and isinstance(actual, ListType):
            return matches(expected.element_type, actual.element_type)

        if isinstance(expected, ArrayType) and isinstance(actual, ArrayType):
            # Mutable: invariant in element type.
            return matches_invariant(expected.element_type, actual.element_type)

        if isinstance(expected, TupleType) and isinstance(actual, TupleType):
            if len(expected.element_types) != len(actual.element_types):
                return False
            return all(
                matches(e, a)
                for e, a in zip(expected.element_types, actual.element_types)
            )

        if isinstance(expected, FuncType) and isinstance(actual, FuncType):
            if len(expected.param_types) != len(actual.param_types):
                return False
            # Contravariant in parameters, covariant in return
            params_ok = all(
                matches(a, e)  # Note: reversed for contravariance
                for e, a in zip(expected.param_types, actual.param_types)
            )
            ret_ok = matches(expected.return_type, actual.return_type)
            # Effect subtyping: actual effects must be a subset of expected effects
            # (a function that does less is acceptable where more is expected)
            effects_ok = self._effects_fit(expected, actual) and (
                not mutual or self._effects_fit(actual, expected)
            )
            return params_ok and ret_ok and effects_ok

        if isinstance(expected, UserType) and isinstance(actual, UserType):
            if (
                expected.name != actual.name
                or expected.definition_scope != actual.definition_scope
            ):
                return False
            if len(expected.type_args) != len(actual.type_args):
                return False
            type_info = self._user_type_info(expected)
            inv = type_info.invariant_params if type_info else frozenset()
            return all(
                matches_invariant(e, a) if i in inv else matches(e, a)
                for i, (e, a) in enumerate(zip(expected.type_args, actual.type_args))
            )

        if isinstance(expected, OptionType) and isinstance(actual, OptionType):
            return matches(expected.value_type, actual.value_type)

        if isinstance(expected, ResultType) and isinstance(actual, ResultType):
            return matches(expected.ok_type, actual.ok_type) and matches(
                expected.err_type, actual.err_type
            )

        if isinstance(expected, MapType) and isinstance(actual, MapType):
            return matches(expected.key_type, actual.key_type) and matches(
                expected.value_type, actual.value_type
            )

        if isinstance(expected, MutableMapType) and isinstance(actual, MutableMapType):
            # Mutable: invariant in key and value types.
            return matches_invariant(
                expected.key_type, actual.key_type
            ) and matches_invariant(expected.value_type, actual.value_type)

        if isinstance(expected, VecType) and isinstance(actual, VecType):
            # Mutable: invariant in element type.
            return matches_invariant(expected.element_type, actual.element_type)

        if isinstance(expected, SetType) and isinstance(actual, SetType):
            # Mutable: invariant in element type.
            return matches_invariant(expected.element_type, actual.element_type)

        if isinstance(expected, AsyncType) and isinstance(actual, AsyncType):
            return matches(expected.result_type, actual.result_type)

        # Primitive types (IntType, FloatType, BoolType, StringType, UnitType)
        # are singletons — same class means same type.
        # Unknown type pair — reject rather than silently accepting
        return type(expected) in (
            IntType,
            FloatType,
            BoolType,
            StringType,
            BytesType,
            UnitType,
        )

    # -----------------------------------------------------------------
    # TypeVar substitution tracking for generic function calls
    # -----------------------------------------------------------------

    @staticmethod
    def _has_type_vars(t: Type) -> bool:
        """Return True if the type contains any TypeVar."""
        if type(t) in _NON_TV_LEAF_TYPES:
            return False
        return bool((t._facts or type_facts(t)).variables)

    @staticmethod
    def _contains_any(t: Type) -> bool:
        """Return True if the type contains Any anywhere inside it."""
        if type(t) in _SIMPLE_LEAF_TYPES:
            return False
        return type_facts(t).has_any

    @staticmethod
    def _apply_substitutions(
        t: Type, subs: dict[str, Type], settled: dict[str, Type] | None = None
    ) -> Type:
        """Replace TypeVars in *t* using the substitution map.

        ``settled`` holds the variables of this call that are worked out, so
        one that occurs often is replaced by one shared type, and, as itself,
        each that is being worked out, which ends a cycle.
        """
        if not subs or type(t) in _NON_TV_LEAF_TYPES:
            return t
        if isinstance(t, TypeVar):
            replacement = subs.get(t.name)
            if replacement is None or type(replacement) in _NON_TV_LEAF_TYPES:
                return replacement or t
            if settled is None:
                settled = {}
            if t.name not in settled:
                settled[t.name] = t
                settled[t.name] = TypeChecker._apply_substitutions(
                    replacement, subs, settled
                )
            return settled[t.name]
        if not TypeChecker._has_type_vars(t):
            return t
        if settled is None:
            settled = {}
        return map_type(t, lambda c: TypeChecker._apply_substitutions(c, subs, settled))

    @staticmethod
    def _occurs_in(name: str, t: Type) -> bool:
        """Return True if the TypeVar *name* appears anywhere inside *t*."""
        variables = (t._facts or type_facts(t)).variables
        return bool(variables) and any(var.name == name for var in variables)

    def _fresh_type_var(self, hint: str = "T") -> TypeVar:
        """Generate a unique fresh TypeVar for inference placeholders.

        Used when a type parameter needs to be introduced without a
        user-provided name (empty list literal, nullary constructor of a
        generic ADT, etc.). The result is later unified at the call site.
        """
        self._fresh_tv_counter += 1
        return TypeVar(f"__fresh_{hint}_{self._fresh_tv_counter}")

    @staticmethod
    def _placeholder_identity_mapping(t: Type) -> dict[str, TypeVar]:
        """Map each inference placeholder in *t* to itself.

        Seeding ``_freshen_type_vars`` with it renames only the type's rigid
        variables and keeps its placeholders unifiable.
        """
        return {
            var.name: var
            for var in type_facts(t).variables
            if _is_fresh_placeholder(var)
        }

    @staticmethod
    def _freshen_type_vars(
        t: Type, prefix: str, mapping: dict[str, TypeVar] | None = None
    ) -> Type:
        """Rename TypeVars in *t* so they don't collide with outer substitutions."""
        if not TypeChecker._has_type_vars(t):
            return t
        if mapping is None:
            mapping = {}
        if isinstance(t, TypeVar):
            if t.name not in mapping:
                mapping[t.name] = TypeVar(f"{prefix}{t.name}", t.numeric)
            return mapping[t.name]
        return map_type(t, lambda c: TypeChecker._freshen_type_vars(c, prefix, mapping))

    def _types_compatible_with_subs(
        self,
        expected: Type,
        actual: Type,
        subs: dict[str, Type],
        *,
        in_recovery: bool = True,
    ) -> bool:
        """Like _types_compatible but tracks TypeVar bindings in *subs*.

        When *expected* is a TypeVar:
          - If already bound in *subs*, check compatibility with the bound type.
          - If unbound, bind it to *actual*.
        When *actual* is a TypeVar (for higher-order generics and function values):
          - Bind it too, after freshening actual-side TypeVars to avoid collisions.

        ``in_recovery`` mirrors the flag on ``_types_structurally_compatible``
        (see that method's docstring).
        """
        if expected is actual and not self._contains_any(expected):
            return True
        if subs:
            # Numeric generics use their common widened type regardless of
            # argument order: Num=Int followed by Float must widen to Float just
            # as Num=Float followed by Int already does.
            if (
                isinstance(expected, TypeVar)
                and expected.numeric
                and isinstance(subs.get(expected.name), (IntType, FloatType))
                and isinstance(actual, (IntType, FloatType))
            ):
                if isinstance(actual, FloatType):
                    subs[expected.name] = _FLOAT_TYPE
                return True
            expected = self._apply_substitutions(expected, subs)
            actual = self._apply_substitutions(actual, subs)
            if expected is actual and not self._contains_any(expected):
                return True
            if (
                type(expected) not in _SIMPLE_LEAF_TYPES
                and (expected._facts or type_facts(expected)).parts
                + (actual._facts or type_facts(actual)).parts
                > 2 * MAX_TYPE_PARTS
            ):
                return False  # chained arguments can double it each time

        if isinstance(expected, AnyType) or isinstance(actual, AnyType):
            if in_recovery and self._already_reported(actual):
                # What this argument was to decide is unknown for the same
                # reason: a result that uses it reports nothing further.
                unknown: dict[str, TypeVar] = {}
                self._freshen_type_vars(expected, "", unknown)
                subs.update(dict.fromkeys(unknown, actual))
            return in_recovery
        # Never is bottom: it should satisfy any expected type without
        # constraining generic substitutions to Never.
        if isinstance(actual, NeverType):
            return True

        if isinstance(expected, TypeVar) and expected == actual:
            # An unbound variable unifies with itself; binding it to itself
            # would fail the occurs check below. The reverse half of an
            # invariant check meets this once the forward half bound a
            # parameter to a placeholder (``Tree[T]`` against ``Leaf``'s
            # ``Tree[__fresh_T_1]``), and so does the result of a generic
            # function whose parameter was just bound (``id`` for ``(T) -> T``).
            return True

        if isinstance(expected, TypeVar):
            if expected.name in subs:
                # Already bound — check the actual type against the bound type
                return self._types_compatible_with_subs(
                    subs[expected.name], actual, subs, in_recovery=in_recovery
                )
            # Unbound — bind it, but refuse to create a cyclic binding
            # (occurs check). Without this, binding T = List[T] produces
            # an infinite type.
            if self._occurs_in(expected.name, actual):
                return False
            if expected.numeric and not _is_numeric(actual):
                if not isinstance(actual, TypeVar):
                    return False
                # Keep the variable that can only be a number unbound, so a
                # later argument is still held to it.
                subs[actual.name] = expected
                return True
            subs[expected.name] = actual
            return True

        # Local recursion helper that propagates the in_recovery flag so a
        # caller passing in_recovery=False is not silently widened back to the
        # default when we recurse into compound types.
        def recurse(e: Type, a: Type, s: dict[str, Type] | None = None) -> bool:
            return self._types_compatible_with_subs(
                e, a, subs if s is None else s, in_recovery=in_recovery
            )

        def matches_invariant(expected_inner: Type, actual_inner: Type) -> bool:
            if expected_inner is actual_inner and not self._contains_any(actual_inner):
                return True
            if not self._has_type_vars(expected_inner) and not self._has_type_vars(
                actual_inner
            ):
                return self._types_structurally_compatible(
                    expected_inner,
                    actual_inner,
                    allow_typevar_wildcards=False,
                    in_recovery=in_recovery,
                    mutual=True,
                )
            trial_subs = dict(subs)
            if not recurse(expected_inner, actual_inner, trial_subs):
                return False
            # Two equal types fit each other. Checking the other way as well
            # takes twice as long for each level they nest.
            expected_inner = self._apply_substitutions(expected_inner, trial_subs)
            actual_inner = self._apply_substitutions(actual_inner, trial_subs)
            if expected_inner != actual_inner and not recurse(
                actual_inner, expected_inner, trial_subs
            ):
                return False
            subs.clear()
            subs.update(trial_subs)
            return True

        if isinstance(actual, TypeVar):
            if actual.name in subs:
                return recurse(expected, subs[actual.name])
            if actual.numeric and not _is_numeric(expected):
                return False
            if self._occurs_in(actual.name, expected):
                return False
            subs[actual.name] = expected
            return True

        if isinstance(expected, TypeParam) or isinstance(actual, TypeParam):
            return bool(expected == actual)

        if type(expected) != type(actual):
            return isinstance(expected, FloatType) and isinstance(actual, IntType)

        if isinstance(expected, ListType) and isinstance(actual, ListType):
            return recurse(expected.element_type, actual.element_type)

        if isinstance(expected, ArrayType) and isinstance(actual, ArrayType):
            return matches_invariant(expected.element_type, actual.element_type)

        if isinstance(expected, TupleType) and isinstance(actual, TupleType):
            if len(expected.element_types) != len(actual.element_types):
                return False
            return all(
                recurse(e, a)
                for e, a in zip(expected.element_types, actual.element_types)
            )

        if isinstance(expected, FuncType) and isinstance(actual, FuncType):
            if len(expected.param_types) != len(actual.param_types):
                return False
            # Contravariant in parameters (reversed), covariant in return
            params_ok = all(
                recurse(a, e) for e, a in zip(expected.param_types, actual.param_types)
            )
            ret_ok = recurse(expected.return_type, actual.return_type)
            return params_ok and ret_ok and self._effects_fit(expected, actual)

        if isinstance(expected, UserType) and isinstance(actual, UserType):
            if (
                expected.name != actual.name
                or expected.definition_scope != actual.definition_scope
            ):
                return False
            if len(expected.type_args) != len(actual.type_args):
                return False
            type_info = self._user_type_info(expected)
            inv = type_info.invariant_params if type_info else frozenset()
            return all(
                matches_invariant(e, a) if i in inv else recurse(e, a)
                for i, (e, a) in enumerate(zip(expected.type_args, actual.type_args))
            )

        if isinstance(expected, OptionType) and isinstance(actual, OptionType):
            return recurse(expected.value_type, actual.value_type)

        if isinstance(expected, ResultType) and isinstance(actual, ResultType):
            return recurse(expected.ok_type, actual.ok_type) and recurse(
                expected.err_type, actual.err_type
            )

        if isinstance(expected, MapType) and isinstance(actual, MapType):
            return recurse(expected.key_type, actual.key_type) and recurse(
                expected.value_type, actual.value_type
            )

        if isinstance(expected, MutableMapType) and isinstance(actual, MutableMapType):
            return matches_invariant(
                expected.key_type, actual.key_type
            ) and matches_invariant(expected.value_type, actual.value_type)

        if isinstance(expected, VecType) and isinstance(actual, VecType):
            return matches_invariant(expected.element_type, actual.element_type)

        if isinstance(expected, SetType) and isinstance(actual, SetType):
            return matches_invariant(expected.element_type, actual.element_type)

        if isinstance(expected, AsyncType) and isinstance(actual, AsyncType):
            return recurse(expected.result_type, actual.result_type)

        return type(expected) in (
            IntType,
            FloatType,
            BoolType,
            StringType,
            BytesType,
            UnitType,
        )


def type_check(program: Program) -> None:
    """
    Type check a Geno program.

    Args:
        program: The program AST to check

    Raises:
        TypeError: If any type errors are found
    """
    checker = TypeChecker()
    checker.check_program(program)


def infer_return_types(program: Program) -> dict[int, str]:
    """The return type each function written without one would have.

    Keyed by the ``id`` of the function's ``InferredType`` return annotation,
    for those whose ``return`` values settle on one known type. Checks
    ``program`` on its own (a partial program from a parse error); its other
    errors are ignored.
    """
    checker = TypeChecker()
    try:
        checker.check_program(program)
    except (TypeError, RecursionError):
        pass
    inferred: dict[int, str] = {}
    for definition in program.definitions:
        functions: list[FunctionDef] = []
        if isinstance(definition, FunctionDef):
            functions.append(definition)
        elif isinstance(definition, ImplDef):
            functions.extend(definition.methods)
        for function in functions:
            annotation = function.return_type
            if isinstance(annotation, InferredType) and isinstance(
                annotation._inferred, Type
            ):
                inferred[id(annotation)] = str(annotation._inferred)
    return inferred
