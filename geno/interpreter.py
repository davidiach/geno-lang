"""
Geno Interpreter
====================

Runtime interpreter for Geno programs.
Executes AST nodes and manages program state.
"""

import builtins as _python
import logging
import math
import sys
import threading
import time
from collections.abc import Callable, Collection, Generator
from contextlib import AbstractContextManager, contextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from functools import partial
from types import MappingProxyType, MethodType
from typing import Any, TypeVar, cast

from . import builtins as _builtins
from .ast_nodes import (  # Types; Expressions; Patterns; Statements; Specifications; Definitions; Program
    FLOAT_PROMOTION_UNKNOWN,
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
    EnsuresClause,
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
    Identifier,
    IfStatement,
    ImplDef,
    ImportStatement,
    IndexAccess,
    IndexAssignStatement,
    IntegerLiteral,
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListLiteral,
    ListPattern,
    LiteralPattern,
    MapLiteral,
    MatchExpr,
    MatchStatement,
    ModuleConstant,
    Pattern,
    PatternDestructureStatement,
    Pipeline,
    PlaceholderExpr,
    Program,
    PropagateExpr,
    RequiresClause,
    RestPattern,
    ReturnStatement,
    SimpleType,
    Statement,
    StringLiteral,
    TraitDef,
    TupleDestructureStatement,
    TupleExpr,
    TuplePattern,
    TypeAlias,
    TypeDef,
    TypedHole,
    TypeIdentifier,
    TypeVariant,
    UnaryOp,
    VariablePattern,
    VarStatement,
    WhileStatement,
    WildcardPattern,
    WithExpr,
    slice_bounds,
)
from .builtin_registry import (
    ALWAYS_AVAILABLE_BUILTINS,
    DEFAULT_ALLOWED_CAPABILITIES,
    allowed_gated_builtins,
    capability_for_source_builtin,
    interpreter_builtin_param_name_lists,
)
from .capabilities import capability_denied_message
from .constructor_args import constructor_argument_order
from .copy_elision import CopyElisionPlan
from .diagnostics import ErrorCode
from .entrypoint import find_entrypoint_main
from .execution_limits import DEFAULT_MAX_RECURSION_DEPTH, call_with_recursion_room
from .extern import python_binding
from .float_promotion import float_shape
from .format_spec import INT_TOO_LARGE_FOR_FLOAT, format_value, runtime_kind
from .harness import example_call_args, example_numbers_match
from .nested_walk import unwind
from .panic_outcome import evaluate_panics_call
from .project_graph import module_display_name
from .runtime_report import (
    ARGUMENT_DISPLAY_LIMIT,
    ASSERT_OPERAND_LIMIT,
    EXAMPLE_ORIGIN,
    TEST_ORIGIN,
    CapturedStack,
    assertion_message,
    contract_message,
)
from .sandbox import (
    RecursionLimitError,
    ResourceLimitExceeded,
    SandboxConfig,
    SandboxError,
    StepLimitExceeded,
)
from .sandbox import TimeoutError as SandboxTimeout
from .stdlib_scope import binds_unqualified, is_stdlib_program
from .tail_calls import mark_self_tail_calls
from .tokens import SourceLocation
from .types import FloatType, FuncType, Type

# Re-export runtime value types for backward compatibility
from .value_copy import copy_value
from .values import (
    _UNBOUND,
    ArrayValue,
    AsyncValue,
    BreakException,
    BuiltinFunction,
    Closure,
    ConstructorValue,
    ContinueException,
    ContractClause,
    ContractFailureReason,
    ContractViolationError,
    Environment,
    GenoRuntimeError,
    ModuleEnvironment,
    MutableMapValue,
    PromotedFunction,
    PropagateException,
    ReturnException,
    RuntimeError,
    RuntimeLimitError,
    SetValue,
    TailCallException,
    TraitImpls,
    TraitMethod,
    VecValue,
)

# =============================================================================
# Constants
# =============================================================================

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# sys.setrecursionlimit is process-global. geno.run() is a documented embedding
# API that may be invoked from multiple threads; a per-run raise/restore races
# — one run's finally could lower the limit while another still needs it, or
# leave it permanently raised. Coordinate with a lock + reference count: raise
# to the max any active run needs, and restore the original only when the last
# active run exits.
_recursion_limit_lock = threading.Lock()
_recursion_limit_refcount = 0
_recursion_limit_original: int | None = None


@contextmanager
def _raised_recursion_limit(needed: int) -> Generator[None, None, None]:
    global _recursion_limit_refcount, _recursion_limit_original
    with _recursion_limit_lock:
        if _recursion_limit_refcount == 0:
            _recursion_limit_original = sys.getrecursionlimit()
        _recursion_limit_refcount += 1
        if needed > sys.getrecursionlimit():
            sys.setrecursionlimit(needed)
    try:
        yield
    finally:
        with _recursion_limit_lock:
            _recursion_limit_refcount -= 1
            if _recursion_limit_refcount == 0 and _recursion_limit_original is not None:
                sys.setrecursionlimit(_recursion_limit_original)
                _recursion_limit_original = None


# Sentinel for unfilled argument slots (not None — that's Geno's Unit value)
_UNFILLED = object()

# A requires failure has no result (None is Geno's Unit, a valid result).
_NO_RESULT = object()

_TYPED_JSON_BUILTINS = frozenset({"json_decode", "json_encode", "json_encode_pretty"})


def _typed_json_needs_a_call(name: str) -> Callable[..., Any]:
    """The value of a typed-JSON builtin reached other than by a direct call."""

    def uncalled(*_args: Any) -> Any:
        raise RuntimeError(
            f"{name} needs the type it works on: call it directly, in checked code"
        )

    return uncalled


# These builtins mutate a validated reference container in place. Their own
# implementations enforce top-level growth; the interpreter only needs to
# inspect the non-target arguments and result for nested resource limits.
_INCREMENTAL_MUTATION_BUILTINS = frozenset(
    {
        "array_set",
        "array_fill",
        "mutable_map_set",
        "mutable_map_delete",
        "vec_push",
        "vec_set",
        "vec_pop",
        "set_add",
        "set_remove",
    }
)
_UNSPECIFIED_CAPABILITIES = object()

# These builtins make the parts of their result themselves, so a part can be
# over a limit that its text or its bounds are within.
_NEW_PARTS_BUILTINS = frozenset(
    {
        "bytes_to_list",
        "cli_args",
        "csv_parse",
        "csv_parse_with_headers",
        "env_get",
        "env_get_or",
        "json_parse",
        "range",
        "regex_find_all",
        "toml_parse",
    }
)

# These pair up what the program passed in.
_PAIRS_BUILTINS = frozenset(
    {"enumerate", "list_enumerate", "list_zip", "map_entries", "zip"}
)
_RESULT_PARTS = {
    **dict.fromkeys(_NEW_PARTS_BUILTINS, "new"),
    **dict.fromkeys(_PAIRS_BUILTINS, "pairs"),
}

# What the collection limits call a value of each sized type.
_SIZED_KINDS: dict[type, str] = {
    int: "Int",
    str: "String",
    bytes: "Bytes",
    list: "List",
    tuple: "Tuple",
    dict: "Map",
    ArrayValue: "Array",
    VecValue: "Vec",
    SetValue: "Set",
    MutableMapValue: "MutableMap",
}

_COLLECTION_LIMITED_BUILTINS = frozenset(
    {
        "append",
        "concat",
        "split",
        "join",
        "replace",
        "range",
        "format",
        "to_string",
        "string_pad_left",
        "string_pad_right",
        "string_repeat",
        "string_split",
        "string_join",
        "string_replace",
        "json_parse",
        "json_stringify",
        "json_stringify_pretty",
        "json_to_string",
        "csv_parse",
        "csv_parse_with_headers",
        "toml_parse",
        "regex_find_all",
        "regex_replace",
        "env_get",
        "env_get_or",
        "cli_args",
        "list_flatten",
        "list_intersperse",
        "array_new",
        "array_from_list",
        "map_from_list",
        "map_insert",
        "map_merge",
        "map_entries",
        "map_keys",
        "map_values",
        "map_from_entries",
        "set_from_list",
        "set_add",
        "set_union",
        "mutable_map_set",
        "vec_push",
        "bytes_from_list",
        "bytes_to_list",
        "bytes_from_utf8",
        "bytes_to_utf8",
        "bytes_from_hex",
        "bytes_to_hex",
        "bytes_from_base64",
        "bytes_to_base64",
        "bytes_concat",
    }
)

# Exception types a builtin may raise as an ordinary, user-facing Geno error
# (bad argument, arithmetic, etc.). Anything outside this set reaching the
# builtin-call catch-all is an internal toolchain defect, not user error, so
# it is logged with its traceback before being surfaced. Base classes only —
# subclasses (KeyError/IndexError ⊂ LookupError, ZeroDivisionError ⊂
# ArithmeticError) are covered transitively. Python's own RuntimeError has its
# own arm there, because of its subclass RecursionError.
_EXPECTED_BUILTIN_ERRORS = (
    ValueError,
    TypeError,
    ArithmeticError,
    AttributeError,
    LookupError,
    OSError,
)


# How many ``sort`` calls may run inside one another's comparators. Each holds
# about 6 KiB of C stack in ``sorted``, which Python's recursion limits do not
# account for: unbounded nesting would overflow the stack and kill the process.
_MAX_NESTED_COMPARATOR_SORTS = 500


# The name a pipeline stage's call finds the piped value under: no program can
# read a name spelled so.
_PIPED_VALUE = "_"


class _ModuleNamespace:
    """A module namespace bound in the importing module's lexical environment."""

    __slots__ = ("members", "name")

    def __init__(self, name: str, members: dict[str, Closure]):
        self.name = name
        self.members = members


def _int_trunc_divmod(a: int, b: int) -> tuple[int, int]:
    """Integer division/modulo with truncation-toward-zero semantics."""
    if b == 0:
        raise ZeroDivisionError("division by zero")
    quotient = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        quotient = -quotient
    remainder = a - (b * quotient)
    return quotient, remainder


def _numeric_mod(a: Any, b: Any) -> Any:
    """Numeric remainder paired with truncation-toward-zero division."""
    if b == 0:
        raise ZeroDivisionError("division by zero")
    if isinstance(a, int) and isinstance(b, int):
        return _int_trunc_divmod(a, b)[1]
    if math.isnan(a) or math.isnan(b) or math.isinf(a):
        return float("nan")
    return math.fmod(a, b)


def _expected_runtime_type_is_float(expected_type: Any) -> bool:
    if isinstance(expected_type, FloatType):
        return True
    return (
        isinstance(expected_type, SimpleType)
        and expected_type.name == "Float"
        and not expected_type.type_params
    )


def _unshared_part(value: Any) -> Any:
    """Return a one-level copy of a value-type container.

    Reference types (Array, Vec, MutableMap, ...) and scalars come back as is,
    and so does a tuple: it cannot be written in place, so a write through it
    rebuilds it around its one element on the path (``_put_tuple_element``).
    """
    if isinstance(value, ConstructorValue):
        return ConstructorValue(value.constructor, dict(value.fields), value.scope)
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return dict(value)
    return value


# A direct index write cannot mutate a value collection in the interpreter.
# A field-write path may still replace elements of one, so keep the
# conservative field-write model, even when evaluating a standalone AST.
_CALL_ARG_COPY_PLAN = CopyElisionPlan(has_untyped_index_writes=False)


def _snapshot_call_argument(value: Any, type_hint: Type | None) -> Any:
    """Snapshot only roots that could expose a later field write."""
    if not isinstance(value, (ConstructorValue, list, dict)):
        return value
    if isinstance(type_hint, Type) and not _CALL_ARG_COPY_PLAN.type_may_reach_mutation(
        type_hint
    ):
        return value
    return _unshared_part(value)


def _put_field(parent: ConstructorValue, name: str, value: Any) -> None:
    """Put *value* in field *name* of a record on a write's path."""
    new_fields = dict(parent.fields)
    new_fields[name] = value
    object.__setattr__(parent, "_fields", MappingProxyType(new_fields))
    object.__setattr__(parent, "_limits_checked", None)


def _put_tuple_element(
    items: tuple[Any, ...],
    position: int,
    put_parent: Callable[[Any], object],
    value: Any,
) -> None:
    """Put back where *items* was a tuple rebuilt with *value* at *position*."""
    put_parent((*items[:position], value, *items[position + 1 :]))


def _widened(value: Any) -> Any:
    """An Int as the Float it is used as; any other value as it is."""
    if type(value) is not int:
        return value
    try:
        return float(value)
    except OverflowError:
        raise RuntimeError(INT_TOO_LARGE_FOR_FLOAT) from None


def _promote_value_of(source: Any, value: Any, shape: Any) -> Any:
    """Promote the *value* of *source* along *shape*, locating a failure there."""
    try:
        return _promote_to_float_shape(value, shape)
    except RuntimeError as error:
        if error.location is None:
            error.location = getattr(source, "location", None)
        raise


def _promote_int_to_expected_float(
    value: Any, expected_type: Any, source: Any = None
) -> Any:
    """Materialise Geno's Int-to-Float compatibility in runtime values.

    Promotion follows the expected type into lists, Options, Results, tuples
    and maps, so an ``Int`` held where a ``Float`` is expected becomes a
    float wherever it sits (#137).  When ``source`` is the expression that
    produced ``value``, the checker's ``_float_promotion`` limits the walk to
    positions whose static type is not already ``Float``.
    """
    if type(value) is int and _expected_runtime_type_is_float(expected_type):
        return _promote_value_of(source, value, "F")
    shape = getattr(source, "_float_promotion", FLOAT_PROMOTION_UNKNOWN)
    if shape is FLOAT_PROMOTION_UNKNOWN:
        shape = float_shape(expected_type)
    if shape is None or shape == "F":
        return value
    return _promote_value_of(source, value, shape)


def _promote_stored(value: Any, source: Expression) -> Any:
    """Widen *value*, which *source* gave, for the type it is stored as."""
    return _promote_int_to_expected_float(value, source._expected_runtime_type, source)


def _promote_to_float_shape(
    value: Any, shape: Any, enclosing: tuple[Any, ...] = ()
) -> Any:
    """Promote along *shape*; see ``geno.float_promotion``.

    *enclosing* holds the shapes of the user types around it, outermost first.
    """
    if shape is None:
        return value
    if shape == "F":
        return _widened(value)
    kind = shape[0]
    if kind == "L" and isinstance(value, ArrayValue):
        value = value._elements  # an array only gets here to be iterated over
    if kind == "L" and isinstance(value, list):
        return [_promote_to_float_shape(item, shape[1], enclosing) for item in value]
    if kind == "T" and isinstance(value, tuple):
        return tuple(
            _promote_to_float_shape(item, item_shape, enclosing)
            for item, item_shape in zip(value, shape[1])
        )
    if kind == "M" and isinstance(value, dict):
        return {
            _promote_to_float_shape(key, shape[1], enclosing): _promote_to_float_shape(
                item, shape[2], enclosing
            )
            for key, item in value.items()
        }
    if isinstance(value, ConstructorValue):
        if kind == "O" and value.constructor == "Some":
            inner = _promote_to_float_shape(value.fields["value"], shape[1], enclosing)
            return ConstructorValue("Some", {"value": inner})
        if kind == "R" and value.constructor in ("Ok", "Err"):
            field, part = (
                ("value", shape[1])
                if value.constructor == "Ok"
                else ("error", shape[2])
            )
            inner = _promote_to_float_shape(value.fields[field], part, enclosing)
            return ConstructorValue(value.constructor, {field: inner})
        if kind == "@":
            outer = enclosing[: shape[1]]
            return _promote_fields(value, enclosing[shape[1]], outer)
        if kind == "U":
            return _promote_fields(value, shape, enclosing)
    if kind == "C":
        return PromotedFunction(value, shape[1], shape[2], enclosing)
    if kind == "A":
        return AsyncValue(PromotedFunction(None, (), shape[1], enclosing), [value])
    return value


def _promote_fields(
    value: ConstructorValue, shape: Any, enclosing: tuple[Any, ...]
) -> ConstructorValue:
    """Copy a value of a user type with its fields promoted along *shape*.

    A field of the same type is followed without recursion: a linked list
    can be longer than the recursion limit.
    """
    parts = shape[1]
    if value.constructor not in parts:
        return value
    itself = ("@", len(enclosing))
    enclosing = (*enclosing, shape)
    copy = ConstructorValue(value.constructor, dict(value.fields), value.scope)
    pending = [copy]
    while pending:
        item = pending.pop()
        fields = dict(item.fields)
        for name, part in parts[item.constructor]:
            field = fields[name]
            if part != itself:
                fields[name] = _promote_to_float_shape(field, part, enclosing)
            elif field.constructor in parts:
                fields[name] = ConstructorValue(
                    field.constructor, dict(field.fields), field.scope
                )
                pending.append(fields[name])
        object.__setattr__(item, "_fields", MappingProxyType(fields))
    return copy


_REJECTION_CONSTRUCTORS = ("Err", "None")


def _explain_rejection_example(
    name: str,
    expected: Any,
    violation: ContractViolationError,
) -> str | None:
    """Explain a ``requires`` clause that rejects its own ``Err`` example.

    A function cannot both contract its happy path with ``requires`` and
    document its rejection path with ``example bad_input -> Err(...)``: the
    precondition is checked before the body runs, so the example can never
    reach the ``Err`` the author wrote (#73). The bare "requires clause
    evaluated to false" reads as a broken example rather than as the design
    conflict it is, which costs a repair loop to work out.

    The violation is recognized by its structured fields (``clause``,
    ``reason``, ``call_depth``), never by its message (proposal 0017). The
    replacement starts with the violation's own message
    (``Precondition failed: f(...) requires ...``, proposal 0018), so the
    report still reads as a precondition failure;
    the caller re-raises it with ``violation.with_message`` so the fields,
    which ``geno test`` classifies by, carry over.

    Returns the replacement message, or ``None`` to leave *violation*
    untouched — this only claims the case it can actually explain.
    """
    if violation.clause != "requires" or violation.reason != "false":
        # A postcondition failure, or the '?' propagation variant of a
        # precondition, is not this conflict.
        return None
    if violation.call_depth != 1:
        # Depth 1 is the call this example made. Deeper means the body ran and
        # a nested call was rejected, so the example's own input was fine.
        return None
    if not isinstance(expected, ConstructorValue):
        return None
    if expected.constructor not in _REJECTION_CONSTRUCTORS:
        return None

    # The violation's own message names the function, its arguments and the
    # clause (proposal 0018): ``Precondition failed: f(a: 0) requires a > 0``.
    return (
        f"{violation.message}: this example expects "
        f"{expected.constructor}, but a requires clause "
        f"rejected the input before the body ran, so the example "
        f"can never reach it. Either drop the requires clause and validate in "
        f"the body, or keep it and example only inputs that satisfy it."
    )


# =============================================================================
# Interpreter
# =============================================================================


def _membership_builtin(expr: BinaryOp, container: Any) -> str:
    """The builtin that tests ``x in container``.

    The checker records it; an unchecked program falls back to the
    container's runtime type.
    """
    if expr._resolved_builtin_name is not None:
        return expr._resolved_builtin_name
    if isinstance(container, str):
        return "string_contains"
    if isinstance(container, dict):
        return "map_contains_key"
    if isinstance(container, list):
        return "contains"
    return "set_contains"


class Interpreter:
    """
    Interpreter for Geno programs.

    Executes a Geno AST and returns the result.
    Manages the runtime environment and handles all language constructs.

    Example:
        interp = Interpreter()
        result = interp.run(program)
    """

    # Maximum recursion depth to prevent stack overflow
    # Set conservatively because each Geno call uses multiple Python stack frames
    # Python's default limit is ~1000, and each Geno call uses ~4-5 Python frames
    MAX_RECURSION_DEPTH = DEFAULT_MAX_RECURSION_DEPTH

    def __init__(
        self,
        check_examples: bool = True,
        max_recursion_depth: int | None = None,
        sandbox_config: SandboxConfig | None = None,
        capabilities: Collection[str] | object | None = _UNSPECIFIED_CAPABILITIES,
    ):
        """
        Initialize the interpreter.

        Args:
            check_examples: Whether to verify example clauses at runtime
            max_recursion_depth: Maximum call stack depth (default: 100)
            sandbox_config: Sandbox configuration (None = use defaults)
            capabilities: Granted runtime capabilities. Omitted uses the CLI-style
                direct interpreter default; None is fail-closed.
        """
        # Whether the copies that ``written_variables`` marks are the only ones
        # that the programs run so far need. Until then every binding copies
        # its value.
        self._shares_values = False
        self._needs_deep_copies = False
        self.global_env: Environment = ModuleEnvironment()
        self.type_defs: dict[str, TypeDef] = {}
        self._scoped_type_defs: dict[str, TypeDef] = {}
        self._field_default_entries: dict[
            tuple[str, str, str], tuple[Expression, Any, Environment]
        ] = {}
        # The functions the entry program can name, for the REPL's completion.
        self.functions: dict[str, FunctionDef] = {}
        # What _verify_examples checks, under the names errors give it: the
        # functions and impl methods of the program and of its own modules.
        self._example_subjects: list[tuple[str, Closure]] = []
        self._dependencies: frozenset[str] = frozenset()
        # Builtins as last seen, including host overrides and capability
        # stubs. Imported modules see these and their own definitions only,
        # never the entry program's functions or imports (see run()).
        self._prelude_bindings: dict[str, BuiltinFunction] = {}
        self._module_parent_env: Environment | None = None
        self.check_examples = check_examples
        self.sandbox_config = sandbox_config or SandboxConfig()
        self.max_recursion_depth = (
            max_recursion_depth
            or self.sandbox_config.max_recursion_depth
            or self.MAX_RECURSION_DEPTH
        )
        self.call_depth = 0
        self._comparator_sorts = 0
        # One (display name, call site) entry per active Geno call; the name is
        # None for a lambda, which reports do not show as a frame (0018).
        self._call_stack: list[tuple[str | None, SourceLocation | None]] = []

        # Step counter for execution budgeting
        self.steps: int = 0
        self.max_steps: int | None = self.sandbox_config.max_steps
        # Comparison-friendly form of max_steps for the per-step fast path
        # (None means unlimited; float("inf") compares correctly with ints).
        self._step_limit: int | float = (
            self.max_steps if self.max_steps is not None else float("inf")
        )

        # Output capture for sandboxed execution
        self.output_buffer: list[str] = []
        # Called with each piece of program output as it is printed. Example
        # output never reaches it.
        self.output_sink: Callable[[str], None] | None = None
        self._output_length = 0
        # Output the last example check printed before it was discarded. The
        # isolated `geno run` lane charges it to `main` (one budget per run).
        self.example_output_length = 0
        self._deadline: float | None = None
        self._event_loop: _ExternEventLoop | None = None
        self._interrupted = False

        # Reverse index: constructor name -> parent type name (O(1) lookup)
        self._constructor_to_type: dict[str, str] = {}

        # ``to_string`` bound to this interpreter's collection cap.  Held
        # separately from the ``to_string`` binding so f-string formatting keeps
        # working when that builtin is replaced by a capability-denied stub.
        # Assigned in _init_builtins below.
        self._builtin_stringify_value: Callable[[Any], str] = _builtins.stringify_value

        # Trait support: (trait_name, type_name) -> {method_name: Closure}
        self.trait_impls: dict[tuple[str, str], dict[str, Closure]] = {}
        # The same by the target's constructor scope: two modules may each
        # have a type of the name.
        self._scoped_impls: dict[tuple[str, str], dict[str, Closure]] = {}

        self._register_builtin_types()
        self._init_builtins()
        capability_grants = (
            DEFAULT_ALLOWED_CAPABILITIES
            if capabilities is _UNSPECIFIED_CAPABILITIES
            else cast(Collection[str] | None, capabilities)
        )
        self.apply_capabilities(capability_grants)

    def apply_capabilities(self, capabilities: Collection[str] | None) -> None:
        """Replace disallowed gated builtins with capability-denied stubs."""
        allowed_gated = allowed_gated_builtins(capabilities)
        # Extern functions are not builtins: their calls check this instead
        # (proposal 0025).
        self._ffi_granted = capabilities is not None and "ffi" in capabilities

        def _make_denied_stub(builtin_name: str):
            capability = capability_for_source_builtin(builtin_name)
            message = capability_denied_message(builtin_name, capability)

            def denied(*args):
                # No location here: _call_function attaches the call site.
                error: Any = RuntimeError(
                    message,
                    error_code=ErrorCode.RUNTIME_CAPABILITY_DENIED,
                )
                if capability is not None:
                    # Provenance for the isolated `geno run` hint: only this
                    # stub sets it, so a panic with the same text gets none.
                    error._geno_capability_denied = capability
                raise error

            return denied

        to_deny: list[str] = []
        for name, value in self.global_env.bindings.items():
            if isinstance(value, BuiltinFunction):
                if name not in ALWAYS_AVAILABLE_BUILTINS and name not in allowed_gated:
                    to_deny.append(name)

        for name in to_deny:
            original = self.global_env.bindings[name]
            self.global_env.bindings[name] = BuiltinFunction(
                name=name,
                func=_make_denied_stub(name),
                arity=original.arity,
                param_names=original.param_names,
            )

    def _register_builtin_types(self) -> None:
        """Register built-in type definitions so the generic constructor path handles them."""
        loc = SourceLocation(line=0, column=0, filename="<builtin>")
        dummy = SimpleType(name="Any", location=loc)

        def _variant(name: str, field_names: list[str]) -> TypeVariant:
            return TypeVariant(
                name=name, fields=[(f, dummy) for f in field_names], location=loc
            )

        builtin_types: list[TypeDef] = [
            TypeDef(
                name="Option",
                type_params=["T"],
                variants=[
                    _variant("Some", ["value"]),
                    _variant("None", []),
                ],
                location=loc,
            ),
            TypeDef(
                name="Result",
                type_params=["T", "E"],
                variants=[
                    _variant("Ok", ["value"]),
                    _variant("Err", ["error"]),
                ],
                location=loc,
            ),
            TypeDef(
                name="JsonValue",
                type_params=[],
                variants=[
                    _variant("JsonString", ["value"]),
                    _variant("JsonInt", ["value"]),
                    _variant("JsonFloat", ["value"]),
                    _variant("JsonBool", ["value"]),
                    _variant("JsonNull", []),
                    _variant("JsonArray", ["items"]),
                    _variant("JsonObject", ["entries"]),
                ],
                location=loc,
            ),
            TypeDef(
                name="HttpResponse",
                type_params=[],
                variants=[
                    _variant("HttpResponse", ["status", "body", "headers"]),
                ],
                location=loc,
            ),
            TypeDef(
                name="HttpRequest",
                type_params=[],
                variants=[
                    _variant(
                        "HttpRequest", ["method", "path", "query", "headers", "body"]
                    ),
                ],
                location=loc,
            ),
            TypeDef(
                name="ProcessResult",
                type_params=[],
                variants=[
                    _variant("ProcessResult", ["exit_code", "stdout", "stderr"]),
                ],
                location=loc,
            ),
            TypeDef(
                name="FileKind",
                type_params=[],
                variants=[
                    _variant("FileKindFile", []),
                    _variant("FileKindDirectory", []),
                    _variant("FileKindSymlink", []),
                    _variant("FileKindOther", []),
                ],
                location=loc,
            ),
            TypeDef(
                name="FileMetadata",
                type_params=[],
                variants=[
                    _variant("FileMetadata", ["kind", "size", "modified_ms"]),
                ],
                location=loc,
            ),
        ]

        for type_def in builtin_types:
            self.type_defs[type_def.name] = type_def
            for variant in type_def.variants:
                self._constructor_to_type[variant.name] = type_def.name

    def _init_builtins(self) -> None:
        """Initialize built-in functions."""
        # Format: (name, func, arity, fallback_param_names)
        builtins: list[tuple[str, Callable[..., Any], int, list[str]]] = [
            # List operations
            ("length", _builtins.builtin_length, 1, ["list"]),
            ("head", _builtins.builtin_head, 1, ["list"]),
            ("tail", _builtins.builtin_tail, 1, ["list"]),
            ("append", _builtins.builtin_append, 2, ["list", "element"]),
            ("concat", _builtins.builtin_concat, 2, ["list1", "list2"]),
            ("set_at", _builtins.builtin_set_at, 3, ["list", "index", "value"]),
            ("slice", _builtins.builtin_slice, 3, ["list", "start", "stop"]),
            ("filter", self._builtin_filter, 2, ["list", "predicate"]),
            ("map", self._builtin_map, 2, ["list", "transform"]),
            ("fold", self._builtin_fold, 3, ["list", "initial", "reducer"]),
            ("contains", _builtins.builtin_contains, 2, ["list", "element"]),
            ("take_while", self._builtin_take_while, 2, ["list", "predicate"]),
            ("all", self._builtin_all, 2, ["list", "predicate"]),
            ("sort", self._builtin_sort, -1, ["list", "comparator"]),
            ("count", self._builtin_count, 2, ["list", "predicate"]),
            ("sort_by", self._builtin_sort_by, 2, ["list", "key_fn"]),
            ("zip", _builtins.builtin_zip, 2, ["list1", "list2"]),
            ("enumerate", self._builtin_enumerate, 1, ["list"]),
            ("flat_map", self._builtin_flat_map, 2, ["list", "fn"]),
            # String operations
            ("split", _builtins.builtin_split, 2, ["text", "delimiter"]),
            ("join", _builtins.builtin_join, 2, ["parts", "separator"]),
            ("trim", _builtins.builtin_trim, 1, ["text"]),
            ("to_lower", _builtins.builtin_to_lower, 1, ["text"]),
            ("to_upper", _builtins.builtin_to_upper, 1, ["text"]),
            ("replace", _builtins.builtin_replace, 3, ["text", "old", "new"]),
            ("ends_with", _builtins.builtin_ends_with, 2, ["text", "suffix"]),
            ("split_once", _builtins.builtin_split_once, 2, ["text", "delimiter"]),
            ("starts_with", _builtins.builtin_starts_with, 2, ["text", "prefix"]),
            ("to_chars", _builtins.builtin_to_chars, 1, ["text"]),
            ("string_trim", _builtins.builtin_string_trim, 1, ["text"]),
            ("string_trim_start", _builtins.builtin_string_trim_start, 1, ["text"]),
            ("string_trim_end", _builtins.builtin_string_trim_end, 1, ["text"]),
            (
                "string_pad_left",
                _builtins.builtin_string_pad_left,
                3,
                ["text", "width", "fill_char"],
            ),
            (
                "string_pad_right",
                _builtins.builtin_string_pad_right,
                3,
                ["text", "width", "fill_char"],
            ),
            ("string_char_at", _builtins.builtin_string_char_at, 2, ["text", "index"]),
            (
                "string_index_of",
                _builtins.builtin_string_index_of,
                2,
                ["text", "substring"],
            ),
            (
                "string_last_index_of",
                _builtins.builtin_string_last_index_of,
                2,
                ["text", "substring"],
            ),
            ("string_repeat", _builtins.builtin_string_repeat, 2, ["text", "count"]),
            (
                "string_substring",
                _builtins.builtin_string_substring,
                3,
                ["text", "start", "stop"],
            ),
            ("string_split", _builtins.builtin_string_split, 2, ["text", "delimiter"]),
            ("string_join", _builtins.builtin_string_join, 2, ["parts", "separator"]),
            (
                "string_replace",
                _builtins.builtin_string_replace,
                3,
                ["text", "old", "new"],
            ),
            ("string_to_upper", _builtins.builtin_string_to_upper, 1, ["text"]),
            ("string_to_lower", _builtins.builtin_string_to_lower, 1, ["text"]),
            (
                "string_starts_with",
                _builtins.builtin_string_starts_with,
                2,
                ["text", "prefix"],
            ),
            (
                "string_ends_with",
                _builtins.builtin_string_ends_with,
                2,
                ["text", "suffix"],
            ),
            (
                "string_contains",
                _builtins.builtin_string_contains,
                2,
                ["text", "substring"],
            ),
            (
                "string_split_once",
                _builtins.builtin_string_split_once,
                2,
                ["text", "delimiter"],
            ),
            # List stdlib wrappers
            ("list_length", _builtins.builtin_list_length, 1, ["list"]),
            ("list_map", self._builtin_list_map, 2, ["list", "transform"]),
            ("list_filter", self._builtin_list_filter, 2, ["list", "predicate"]),
            # Math stdlib builtins
            ("math_abs", _builtins.builtin_math_abs, 1, ["value"]),
            ("math_min", _builtins.builtin_math_min, 2, ["a", "b"]),
            ("math_max", _builtins.builtin_math_max, 2, ["a", "b"]),
            ("math_clamp", _builtins.builtin_math_clamp, 3, ["value", "lo", "hi"]),
            ("math_floor", _builtins.builtin_math_floor, 1, ["value"]),
            ("math_ceil", _builtins.builtin_math_ceil, 1, ["value"]),
            ("math_round", _builtins.builtin_math_round, 1, ["value"]),
            ("math_sqrt", _builtins.builtin_math_sqrt, 1, ["value"]),
            ("math_log", _builtins.builtin_math_log, 1, ["value"]),
            ("math_sin", _builtins.builtin_math_sin, 1, ["value"]),
            ("math_cos", _builtins.builtin_math_cos, 1, ["value"]),
            ("math_pi", _builtins.builtin_math_pi, 0, []),
            ("math_e", _builtins.builtin_math_e, 0, []),
            ("math_random_int", _builtins.builtin_math_random_int, 2, ["lo", "hi"]),
            ("math_random_float", _builtins.builtin_math_random_float, 0, []),
            # Map stdlib builtins
            ("map_from_list", _builtins.builtin_map_from_list, 1, ["pairs"]),
            ("map_merge", _builtins.builtin_map_merge, 2, ["map1", "map2"]),
            ("map_filter_map", self._builtin_map_filter_map, 2, ["map", "predicate"]),
            ("map_map_values", self._builtin_map_map_values, 2, ["map", "transform"]),
            ("map_entries", _builtins.builtin_map_entries, 1, ["map"]),
            ("map_from_entries", _builtins.builtin_map_from_entries, 1, ["entries"]),
            # Result stdlib builtins
            ("result_map", self._builtin_result_map, 2, ["result", "f"]),
            ("result_map_err", self._builtin_result_map_err, 2, ["result", "f"]),
            ("result_and_then", self._builtin_result_and_then, 2, ["result", "f"]),
            (
                "result_unwrap_or",
                _builtins.builtin_result_unwrap_or,
                2,
                ["result", "default"],
            ),
            ("result_unwrap", _builtins.builtin_result_unwrap, 1, ["result"]),
            (
                "result_expect",
                _builtins.builtin_result_expect,
                2,
                ["result", "message"],
            ),
            ("result_is_ok", _builtins.builtin_result_is_ok, 1, ["result"]),
            ("result_is_err", _builtins.builtin_result_is_err, 1, ["result"]),
            ("result_to_option", _builtins.builtin_result_to_option, 1, ["result"]),
            # Option stdlib builtins
            ("option_map", self._builtin_option_map, 2, ["option", "f"]),
            ("option_and_then", self._builtin_option_and_then, 2, ["option", "f"]),
            (
                "option_unwrap_or",
                _builtins.builtin_option_unwrap_or,
                2,
                ["option", "default"],
            ),
            (
                "option_expect",
                _builtins.builtin_option_expect,
                2,
                ["option", "message"],
            ),
            ("option_is_some", _builtins.builtin_option_is_some, 1, ["option"]),
            ("option_is_none", _builtins.builtin_option_is_none, 1, ["option"]),
            ("option_flatten", _builtins.builtin_option_flatten, 1, ["option"]),
            (
                "option_to_result",
                _builtins.builtin_option_to_result,
                2,
                ["option", "err"],
            ),
            # Path stdlib builtins
            ("path_join", _builtins.builtin_path_join, 2, ["base", "child"]),
            ("path_parent", _builtins.builtin_path_parent, 1, ["path"]),
            ("path_filename", _builtins.builtin_path_filename, 1, ["path"]),
            ("path_extension", _builtins.builtin_path_extension, 1, ["path"]),
            ("path_is_absolute", _builtins.builtin_path_is_absolute, 1, ["path"]),
            # DateTime stdlib builtins
            ("datetime_now", _builtins.builtin_datetime_now, 0, []),
            (
                "datetime_format",
                _builtins.builtin_datetime_format,
                2,
                ["timestamp", "fmt"],
            ),
            ("datetime_parse", _builtins.builtin_datetime_parse, 2, ["text", "fmt"]),
            (
                "datetime_elapsed",
                _builtins.builtin_datetime_elapsed,
                2,
                ["start", "end_time"],
            ),
            # List stdlib builtins
            ("list_zip", _builtins.builtin_list_zip, 2, ["list1", "list2"]),
            ("list_enumerate", self._builtin_enumerate, 1, ["list"]),
            ("list_all", self._builtin_list_all, 2, ["list", "predicate"]),
            ("list_flatten", _builtins.builtin_list_flatten, 1, ["lists"]),
            ("list_chunk", _builtins.builtin_list_chunk, 2, ["list", "size"]),
            ("list_take", _builtins.builtin_list_take, 2, ["list", "count"]),
            ("list_drop", _builtins.builtin_list_drop, 2, ["list", "count"]),
            ("list_get", _builtins.builtin_list_get, 2, ["list", "index"]),
            ("list_first", _builtins.builtin_list_first, 1, ["list"]),
            ("list_last", _builtins.builtin_list_last, 1, ["list"]),
            ("list_find", self._builtin_list_find, 2, ["list", "predicate"]),
            (
                "list_find_index",
                self._builtin_list_find_index,
                2,
                ["list", "predicate"],
            ),
            ("list_any", self._builtin_list_any, 2, ["list", "predicate"]),
            (
                "list_fold_right",
                self._builtin_list_fold_right,
                3,
                ["list", "init", "f"],
            ),
            (
                "list_intersperse",
                _builtins.builtin_list_intersperse,
                2,
                ["list", "separator"],
            ),
            ("list_group_by", self._builtin_list_group_by, 2, ["list", "key_fn"]),
            # Math operations
            ("add", lambda a, b: a + b, 2, ["a", "b"]),
            ("subtract", lambda a, b: a - b, 2, ["a", "b"]),
            ("multiply", lambda a, b: a * b, 2, ["a", "b"]),
            ("divide", _builtins.builtin_divide, 2, ["a", "b"]),
            ("sqrt", _builtins.builtin_sqrt, 1, ["value"]),
            ("floor", _builtins.builtin_floor, 1, ["value"]),
            ("ceil", _builtins.builtin_ceil, 1, ["value"]),
            ("round", _builtins.builtin_round, 1, ["value"]),
            ("max", _builtins.builtin_max, 2, ["a", "b"]),
            ("min", _builtins.builtin_min, 2, ["a", "b"]),
            ("sum", _builtins.builtin_sum, 1, ["list"]),
            ("float_sum", _builtins.builtin_float_sum, 1, ["list"]),
            ("list_min", _builtins.builtin_list_min, 1, ["list"]),
            ("list_max", _builtins.builtin_list_max, 1, ["list"]),
            ("is_empty", _builtins.builtin_is_empty, 1, ["list"]),
            ("list_index_of", _builtins.builtin_list_index_of, 2, ["list", "element"]),
            ("unique", _builtins.builtin_unique, 1, ["list"]),
            ("string_is_empty", _builtins.builtin_string_is_empty, 1, ["text"]),
            ("string_reverse", _builtins.builtin_string_reverse, 1, ["text"]),
            ("string_lines", _builtins.builtin_string_lines, 1, ["text"]),
            ("string_words", _builtins.builtin_string_words, 1, ["text"]),
            ("string_is_digit", _builtins.builtin_string_is_digit, 1, ["text"]),
            ("string_is_alpha", _builtins.builtin_string_is_alpha, 1, ["text"]),
            (
                "string_is_alphanumeric",
                _builtins.builtin_string_is_alphanumeric,
                1,
                ["text"],
            ),
            (
                "string_is_whitespace",
                _builtins.builtin_string_is_whitespace,
                1,
                ["text"],
            ),
            ("string_is_upper", _builtins.builtin_string_is_upper, 1, ["text"]),
            ("string_is_lower", _builtins.builtin_string_is_lower, 1, ["text"]),
            ("clamp", _builtins.builtin_clamp, 3, ["value", "min", "max"]),
            ("abs", lambda x: abs(x), 1, ["value"]),
            # Type predicates
            # Conversions
            ("parse_int", _builtins.builtin_parse_int, 1, ["text"]),
            ("parse_float", _builtins.builtin_parse_float, 1, ["text"]),
            (
                "to_string",
                _builtins._bounded_stringify_value,
                1,
                ["value"],
            ),
            ("float_to_int", _builtins.builtin_float_to_int, 1, ["value"]),
            ("int_to_float", lambda x: float(x), 1, ["value"]),
            # List extras
            ("reverse", _builtins.builtin_reverse, 1, ["list"]),
            ("bit_or", _builtins.builtin_bit_or, 2, ["a", "b"]),
            ("range", _builtins.builtin_range, -1, ["start", "end"]),
            # String extras
            ("substring", _builtins.builtin_substring, 3, ["text", "start", "stop"]),
            ("format", _builtins.builtin_format, 2, ["template", "values"]),
            # Char code operations
            ("char_code", _builtins.builtin_char_code, 1, ["text"]),
            ("from_char_code", _builtins.builtin_from_char_code, 1, ["code"]),
            # Option operations
            ("is_some", _builtins.builtin_is_some, 1, ["option"]),
            ("is_none", _builtins.builtin_is_none, 1, ["option"]),
            ("panic", _builtins.builtin_panic, 1, ["message"]),
            ("unwrap", _builtins.builtin_unwrap, 1, ["option"]),
            ("unwrap_or", _builtins.builtin_unwrap_or, 2, ["option", "default"]),
            # Map operations
            ("map_insert", _builtins.builtin_map_insert, 3, ["map", "key", "value"]),
            ("map_get", _builtins.builtin_map_get, 2, ["map", "key"]),
            ("map_size", _builtins.builtin_map_size, 1, ["map"]),
            ("map_contains_key", _builtins.builtin_map_contains_key, 2, ["map", "key"]),
            (
                "map_get_or",
                _builtins.builtin_map_get_or,
                3,
                ["map", "key", "default"],
            ),
            ("map_is_empty", _builtins.builtin_map_is_empty, 1, ["map"]),
            ("map_remove", _builtins.builtin_map_remove, 2, ["map", "key"]),
            ("map_keys", _builtins.builtin_map_keys, 1, ["map"]),
            ("map_values", _builtins.builtin_map_values, 1, ["map"]),
            # IO (for REPL)
            ("print", self._builtin_print, 1, ["value"]),
            # Clock / random
            ("clock_now", _builtins.builtin_clock_now, 0, []),
            ("clock_format", _builtins.builtin_clock_format, 2, ["timestamp", "fmt"]),
            ("clock_parse", _builtins.builtin_clock_parse, 2, ["text", "fmt"]),
            (
                "clock_elapsed",
                _builtins.builtin_clock_elapsed,
                2,
                ["start", "end_time"],
            ),
            ("random_int", _builtins.builtin_random_int, 2, ["min", "max"]),
            ("random_float", _builtins.builtin_random_float, 0, []),
            # sleep_ms is gated behind a host callback (installed by
            # install_clock_callbacks) so RunConfig.capabilities can deny it.
            ("sleep_ms", self._stub_host_callback("sleep_ms"), 1, ["ms"]),
            # Bytes operations (always available)
            ("bytes_from_list", _builtins.builtin_bytes_from_list, 1, ["xs"]),
            ("bytes_to_list", _builtins.builtin_bytes_to_list, 1, ["data"]),
            ("bytes_from_utf8", _builtins.builtin_bytes_from_utf8, 1, ["text"]),
            ("bytes_to_utf8", _builtins.builtin_bytes_to_utf8, 1, ["data"]),
            ("bytes_from_hex", _builtins.builtin_bytes_from_hex, 1, ["text"]),
            ("bytes_to_hex", _builtins.builtin_bytes_to_hex, 1, ["data"]),
            ("bytes_from_base64", _builtins.builtin_bytes_from_base64, 1, ["text"]),
            ("bytes_to_base64", _builtins.builtin_bytes_to_base64, 1, ["data"]),
            ("bytes_length", _builtins.builtin_bytes_length, 1, ["data"]),
            (
                "bytes_slice",
                _builtins.builtin_bytes_slice,
                3,
                ["data", "start", "stop"],
            ),
            ("bytes_concat", _builtins.builtin_bytes_concat, 2, ["left", "right"]),
            # Host-callback builtins (stubs until replaced by host)
            ("fs_read_text", self._stub_host_callback("fs_read_text"), 1, ["path"]),
            (
                "fs_write_text",
                self._stub_host_callback("fs_write_text"),
                2,
                ["path", "content"],
            ),
            ("fs_read_bytes", self._stub_host_callback("fs_read_bytes"), 1, ["path"]),
            (
                "fs_write_bytes",
                self._stub_host_callback("fs_write_bytes"),
                2,
                ["path", "content"],
            ),
            (
                "fs_each_line",
                self._stub_host_callback("fs_each_line"),
                2,
                ["path", "callback"],
            ),
            (
                "fs_each_chunk",
                self._stub_host_callback("fs_each_chunk"),
                3,
                ["path", "chunk_size", "callback"],
            ),
            ("fs_list_dir", self._stub_host_callback("fs_list_dir"), 1, ["path"]),
            ("fs_exists", self._stub_host_callback("fs_exists"), 1, ["path"]),
            ("fs_metadata", self._stub_host_callback("fs_metadata"), 1, ["path"]),
            (
                "fs_symlink_metadata",
                self._stub_host_callback("fs_symlink_metadata"),
                1,
                ["path"],
            ),
            (
                "fs_canonicalize",
                self._stub_host_callback("fs_canonicalize"),
                1,
                ["path"],
            ),
            ("http_fetch", self._stub_host_callback("http_fetch"), 1, ["url"]),
            (
                "http_fetch_bytes",
                self._stub_host_callback("http_fetch_bytes"),
                1,
                ["url"],
            ),
            ("http_post", self._stub_host_callback("http_post"), 2, ["url", "body"]),
            (
                "http_request",
                self._stub_host_callback("http_request"),
                4,
                ["method", "url", "headers", "body"],
            ),
            # Serve builtins (HOF — needs interpreter self)
            ("http_listen", self._stub_host_callback("http_listen"), 1, ["port"]),
            (
                "http_route",
                self._stub_host_callback("http_route"),
                3,
                ["method", "path", "handler"],
            ),
            (
                "http_respond",
                _builtins.builtin_http_respond,
                3,
                ["status", "headers", "body"],
            ),
            # JSON builtins
            ("json_parse", _builtins.builtin_json_parse, 1, ["text"]),
            ("json_stringify", _builtins.builtin_json_stringify, 1, ["value"]),
            (
                "json_stringify_pretty",
                _builtins.builtin_json_stringify_pretty,
                2,
                ["value", "indent"],
            ),
            ("json_to_string", _builtins.builtin_json_to_string, 1, ["value"]),
            # Typed JSON needs the codec of its call, which only a direct
            # call carries (see _eval_typed_json).
            ("json_decode", _typed_json_needs_a_call("json_decode"), 1, ["text"]),
            ("json_encode", _typed_json_needs_a_call("json_encode"), 1, ["value"]),
            (
                "json_encode_pretty",
                _typed_json_needs_a_call("json_encode_pretty"),
                2,
                ["value", "indent"],
            ),
            ("csv_parse", _builtins.builtin_csv_parse, 1, ["text"]),
            (
                "csv_parse_with_headers",
                _builtins.builtin_csv_parse_with_headers,
                1,
                ["text"],
            ),
            ("toml_parse", _builtins.builtin_toml_parse, 1, ["text"]),
            # Process execution (capability-gated, host callback stubs)
            ("exec", self._stub_host_callback("exec"), 1, ["command"]),
            (
                "exec_with_input",
                self._stub_host_callback("exec_with_input"),
                2,
                ["command", "stdin"],
            ),
            ("spawn", self._stub_host_callback("spawn"), 2, ["program", "args"]),
            (
                "spawn_with_input",
                self._stub_host_callback("spawn_with_input"),
                3,
                ["program", "args", "stdin"],
            ),
            # Stdin (capability-gated, host callback stub)
            (
                "stdin_read_all",
                self._stub_host_callback("stdin_read_all"),
                0,
                [],
            ),
            (
                "stdin_each_line",
                self._stub_host_callback("stdin_each_line"),
                1,
                ["callback"],
            ),
            # Environment variable builtins (capability-gated)
            ("env_get", _builtins.builtin_env_get, 1, ["name"]),
            ("env_get_or", _builtins.builtin_env_get_or, 2, ["name", "default"]),
            ("cli_args", _builtins.builtin_cli_args, 0, []),
            # Graphics builtins (stubs in interpreter mode)
            ("clear_screen", _builtins.builtin_clear_screen, 1, ["color"]),
            (
                "draw_rect",
                _builtins.builtin_draw_rect,
                5,
                ["x", "y", "width", "height", "color"],
            ),
            (
                "draw_rect_outline",
                _builtins.builtin_draw_rect_outline,
                5,
                ["x", "y", "width", "height", "color"],
            ),
            (
                "draw_circle",
                _builtins.builtin_draw_circle,
                4,
                ["x", "y", "radius", "color"],
            ),
            (
                "draw_line",
                _builtins.builtin_draw_line,
                5,
                ["x1", "y1", "x2", "y2", "color"],
            ),
            (
                "draw_text",
                _builtins.builtin_draw_text,
                5,
                ["text", "x", "y", "size", "color"],
            ),
            ("screen_width", _builtins.builtin_screen_width, 0, []),
            ("screen_height", _builtins.builtin_screen_height, 0, []),
            # Input builtins (stubs in interpreter mode)
            ("is_key_down", _builtins.builtin_is_key_down, 1, ["key"]),
            ("is_key_pressed", _builtins.builtin_is_key_pressed, 1, ["key"]),
            # Mouse input builtins (stubs in interpreter mode)
            ("mouse_x", _builtins.builtin_mouse_x, 0, []),
            ("mouse_y", _builtins.builtin_mouse_y, 0, []),
            ("is_mouse_down", _builtins.builtin_is_mouse_down, 0, []),
            ("is_mouse_clicked", _builtins.builtin_is_mouse_clicked, 0, []),
            # Text input builtins (stubs in interpreter mode)
            ("get_text_input", _builtins.builtin_get_text_input, 0, []),
            ("clear_text_input", _builtins.builtin_clear_text_input, 0, []),
            # Array operations
            ("array_new", _builtins.builtin_array_new, 2, ["size", "default"]),
            ("array_from_list", _builtins.builtin_array_from_list, 1, ["list"]),
            ("array_get", _builtins.builtin_array_get, 2, ["array", "index"]),
            ("array_set", _builtins.builtin_array_set, 3, ["array", "index", "value"]),
            ("array_length", _builtins.builtin_array_length, 1, ["array"]),
            ("array_to_list", _builtins.builtin_array_to_list, 1, ["array"]),
            ("array_fill", _builtins.builtin_array_fill, 2, ["array", "value"]),
            ("array_copy", _builtins.builtin_array_copy, 1, ["array"]),
            # MutableMap operations
            ("mutable_map_new", _builtins.builtin_mutable_map_new, 0, []),
            (
                "mutable_map_set",
                _builtins.builtin_mutable_map_set,
                3,
                ["map", "key", "value"],
            ),
            ("mutable_map_get", _builtins.builtin_mutable_map_get, 2, ["map", "key"]),
            (
                "mutable_map_contains",
                _builtins.builtin_mutable_map_contains,
                2,
                ["map", "key"],
            ),
            (
                "mutable_map_delete",
                _builtins.builtin_mutable_map_delete,
                2,
                ["map", "key"],
            ),
            ("mutable_map_size", _builtins.builtin_mutable_map_size, 1, ["map"]),
            (
                "mutable_map_is_empty",
                _builtins.builtin_mutable_map_is_empty,
                1,
                ["map"],
            ),
            ("mutable_map_keys", _builtins.builtin_mutable_map_keys, 1, ["map"]),
            # Vec operations
            ("vec_new", _builtins.builtin_vec_new, 0, []),
            ("vec_push", _builtins.builtin_vec_push, 2, ["vec", "item"]),
            ("vec_get", _builtins.builtin_vec_get, 2, ["vec", "index"]),
            ("vec_set", _builtins.builtin_vec_set, 3, ["vec", "index", "value"]),
            ("vec_length", _builtins.builtin_vec_length, 1, ["vec"]),
            ("vec_pop", _builtins.builtin_vec_pop, 1, ["vec"]),
            ("vec_to_list", _builtins.builtin_vec_to_list, 1, ["vec"]),
            ("vec_from_list", _builtins.builtin_vec_from_list, 1, ["list"]),
            # Set operations
            ("set_new", _builtins.builtin_set_new, 0, []),
            ("set_from_list", _builtins.builtin_set_from_list, 1, ["list"]),
            ("set_add", _builtins.builtin_set_add, 2, ["set", "item"]),
            ("set_remove", _builtins.builtin_set_remove, 2, ["set", "item"]),
            ("set_contains", _builtins.builtin_set_contains, 2, ["set", "item"]),
            ("set_size", _builtins.builtin_set_size, 1, ["set"]),
            ("set_is_empty", _builtins.builtin_set_is_empty, 1, ["set"]),
            ("set_to_list", _builtins.builtin_set_to_list, 1, ["set"]),
            ("set_union", _builtins.builtin_set_union, 2, ["a", "b"]),
            ("set_intersection", _builtins.builtin_set_intersection, 2, ["a", "b"]),
            # Regex operations (capability-gated)
            ("regex_match", _builtins.builtin_regex_match, 2, ["pattern", "text"]),
            (
                "regex_find_all",
                _builtins.builtin_regex_find_all,
                2,
                ["pattern", "text"],
            ),
            (
                "regex_replace",
                _builtins.builtin_regex_replace,
                3,
                ["pattern", "replacement", "text"],
            ),
        ]

        # Bind the sandbox limit as an _InterpreterCap so the builtin pre-checks
        # enforce *this* interpreter's cap and ignore the process-wide one that
        # ``_builtins.set_max_collection_size`` still governs for direct callers.
        cap = _builtins._InterpreterCap(self.sandbox_config.max_collection_size)

        shared_param_names = interpreter_builtin_param_name_lists()
        # Kept apart from the global environment, which a program's own
        # functions may shadow: `x in c` always calls the builtin.
        self._builtin_functions: dict[str, BuiltinFunction] = {}
        for name, func, arity, param_names in builtins:
            if name in _COLLECTION_LIMITED_BUILTINS:
                func = partial(func, max_collection_size=cap)
            if name == "json_parse":
                # A long integer literal is read within this interpreter's limit.
                func = partial(
                    func, max_integer_bits=self.sandbox_config.max_integer_bits
                )
            if name == "to_string":
                self._builtin_stringify_value = func
            resolved_param_names = shared_param_names.get(name, param_names)
            builtin = BuiltinFunction(
                name,
                func,
                arity,
                resolved_param_names.copy(),
                _RESULT_PARTS.get(name, "program"),
            )
            self._builtin_functions[name] = builtin
            self.global_env.bind(name, builtin)

    # =========================================================================
    # Host Callback Stubs
    # =========================================================================

    def _stub_host_callback(self, name: str) -> Any:
        """Return a stub function that raises RUNTIME_HOST_CALLBACK_MISSING."""
        from .diagnostics import ErrorCode

        def stub(*args):
            raise RuntimeError(
                f"Host callback not provided for '{name}'. "
                f"Provide a callback via RunConfig.host_callbacks.",
                error_code=ErrorCode.RUNTIME_HOST_CALLBACK_MISSING,
            )

        return stub

    # =========================================================================
    # Built-in Function Implementations (callback-dependent)
    # =========================================================================

    def _builtin_enumerate(self, lst: Any) -> list:
        pairs = _builtins.builtin_enumerate(lst)
        if pairs:
            self._check_value_size(pairs[-1][0], None)
        return pairs

    def _builtin_filter(self, lst: Any, pred: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"filter expects list, got {type(lst).__name__}")
        result: list[Any] = []
        for item in lst:
            if self._call_function(pred, [item], trusted=True):
                result.append(item)
        return result

    def _builtin_count(self, lst: Any, pred: Any) -> int:
        if not isinstance(lst, list):
            raise RuntimeError(f"count expects list, got {type(lst).__name__}")
        return sum(1 for item in lst if self._call_function(pred, [item], trusted=True))

    def _builtin_map(self, lst: Any, func: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"map expects list, got {type(lst).__name__}")
        return [self._call_function(func, [item], trusted=True) for item in lst]

    def _builtin_list_map(self, lst: Any, func: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"list_map expects list, got {type(lst).__name__}")
        return [self._call_function(func, [item], trusted=True) for item in lst]

    def _builtin_list_filter(self, lst: Any, pred: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"list_filter expects list, got {type(lst).__name__}")
        result: list[Any] = []
        for item in lst:
            if self._call_function(pred, [item], trusted=True):
                result.append(item)
        return result

    def _builtin_flat_map(self, lst: Any, func: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"flat_map expects list, got {type(lst).__name__}")
        limit = self.sandbox_config.max_collection_size
        result: list[Any] = []
        for item in lst:
            mapped = self._call_function(func, [item], trusted=True)
            if not isinstance(mapped, list):
                raise RuntimeError("flat_map: function must return a list")
            expected = len(result) + len(mapped)
            if expected > limit:
                raise RuntimeLimitError(
                    f"List size exceeds limit ({expected} > {limit})",
                    limit="collection size",
                )
            result.extend(mapped)
        return result

    def _builtin_fold(self, lst: Any, init: Any, func: Any) -> Any:
        if not isinstance(lst, list):
            raise RuntimeError(f"fold expects list, got {type(lst).__name__}")
        acc = init
        limit = self.sandbox_config.max_collection_size
        for item in lst:
            acc = self._call_function(func, [acc, item], trusted=True)
            # Match compiler semantics: check intermediate accumulator size
            if isinstance(acc, (str, bytes, list)):
                if len(acc) > limit:
                    kind = (
                        "String"
                        if isinstance(acc, str)
                        else ("Bytes" if isinstance(acc, bytes) else "List")
                    )
                    raise RuntimeLimitError(
                        f"{kind} size exceeds limit ({len(acc)} > {limit})",
                        limit="collection size",
                    )
        return acc

    def _builtin_take_while(self, lst: Any, pred: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"take_while expects list, got {type(lst).__name__}")
        result = []
        for item in lst:
            if self._call_function(pred, [item], trusted=True):
                result.append(item)
            else:
                break
        return result

    def _builtin_all(self, lst: Any, pred: Any) -> bool:
        if not isinstance(lst, list):
            raise RuntimeError(f"all expects list, got {type(lst).__name__}")
        return all(self._call_function(pred, [item], trusted=True) for item in lst)

    def _builtin_list_find(self, lst: Any, pred: Any) -> Any:
        if not isinstance(lst, list):
            raise RuntimeError(f"list_find expects list, got {type(lst).__name__}")
        from .values import ConstructorValue

        for item in lst:
            if self._call_function(pred, [item], trusted=True):
                return ConstructorValue("Some", {"value": item})
        return ConstructorValue("None", {})

    def _builtin_list_find_index(self, lst: Any, pred: Any) -> Any:
        if not isinstance(lst, list):
            raise RuntimeError(
                f"list_find_index expects list, got {type(lst).__name__}"
            )
        from .values import ConstructorValue

        for i, item in enumerate(lst):
            if self._call_function(pred, [item], trusted=True):
                return ConstructorValue("Some", {"value": i})
        return ConstructorValue("None", {})

    def _builtin_list_all(self, lst: Any, pred: Any) -> bool:
        if not isinstance(lst, list):
            raise RuntimeError(f"list_all expects list, got {type(lst).__name__}")
        return all(self._call_function(pred, [item], trusted=True) for item in lst)

    def _builtin_list_any(self, lst: Any, pred: Any) -> bool:
        if not isinstance(lst, list):
            raise RuntimeError(f"list_any expects list, got {type(lst).__name__}")
        return any(self._call_function(pred, [item], trusted=True) for item in lst)

    def _builtin_list_fold_right(self, lst: Any, init: Any, f: Any) -> Any:
        if not isinstance(lst, list):
            raise RuntimeError(
                f"list_fold_right expects list, got {type(lst).__name__}"
            )
        acc = init
        for item in reversed(lst):
            acc = self._call_function(f, [item, acc], trusted=True)
        return acc

    def _builtin_list_group_by(self, lst: Any, key_fn: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"list_group_by expects list, got {type(lst).__name__}")
        groups: list[tuple[Any, list[Any]]] = []
        for item in lst:
            k = self._call_function(key_fn, [item], trusted=True)
            for existing_key, items in groups:
                if self._values_equal(existing_key, k):
                    items.append(item)
                    break
            else:
                self._check_collection_size("Tuple", 2, None)
                groups.append((k, [item]))
        return groups

    def _builtin_map_filter_map(self, m: Any, pred: Any) -> dict:
        if not isinstance(m, dict):
            raise RuntimeError(f"map_filter_map expects map, got {type(m).__name__}")
        result = {}
        for k, v in m.items():
            if self._call_function(pred, [k, v], trusted=True):
                result[k] = v
        return result

    def _builtin_map_map_values(self, m: Any, f: Any) -> dict:
        if not isinstance(m, dict):
            raise RuntimeError(f"map_map_values expects map, got {type(m).__name__}")
        return {k: self._call_function(f, [v], trusted=True) for k, v in m.items()}

    def _builtin_result_map(self, result: Any, f: Any) -> Any:
        from .values import ConstructorValue

        if isinstance(result, ConstructorValue) and result.constructor == "Ok":
            return ConstructorValue(
                "Ok",
                {
                    "value": self._call_function(
                        f, [result.fields["value"]], trusted=True
                    )
                },
            )
        return result

    def _builtin_result_map_err(self, result: Any, f: Any) -> Any:
        from .values import ConstructorValue

        if isinstance(result, ConstructorValue) and result.constructor == "Err":
            return ConstructorValue(
                "Err",
                {
                    "error": self._call_function(
                        f, [result.fields["error"]], trusted=True
                    )
                },
            )
        return result

    def _builtin_result_and_then(self, result: Any, f: Any) -> Any:
        from .values import ConstructorValue

        if isinstance(result, ConstructorValue) and result.constructor == "Ok":
            return self._call_function(f, [result.fields["value"]], trusted=True)
        return result

    def _builtin_option_map(self, option: Any, f: Any) -> Any:
        from .values import ConstructorValue

        if isinstance(option, ConstructorValue) and option.constructor == "Some":
            return ConstructorValue(
                "Some",
                {
                    "value": self._call_function(
                        f, [option.fields["value"]], trusted=True
                    )
                },
            )
        # Match compiled behaviour: any non-Some (including ill-typed inputs)
        # collapses to a fresh None.
        return ConstructorValue("None", {})

    def _builtin_option_and_then(self, option: Any, f: Any) -> Any:
        from .values import ConstructorValue

        if isinstance(option, ConstructorValue) and option.constructor == "Some":
            return self._call_function(f, [option.fields["value"]], trusted=True)
        return ConstructorValue("None", {})

    def _builtin_sort(self, lst: Any, cmp: Any = None) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"sort expects list, got {type(lst).__name__}")
        if cmp is None:
            return sorted(lst, key=_builtins._geno_sort_key)
        import functools

        def comparator(a, b):
            return self._call_function(cmp, [a, b], trusted=True)

        if self._comparator_sorts >= _MAX_NESTED_COMPARATOR_SORTS:
            raise RecursionLimitError(
                f"Maximum depth of nested sorts exceeded "
                f"({_MAX_NESTED_COMPARATOR_SORTS}). Check for infinite recursion."
            )
        self._comparator_sorts += 1
        try:
            return sorted(lst, key=functools.cmp_to_key(comparator))
        finally:
            self._comparator_sorts -= 1

    def _builtin_sort_by(self, lst: Any, key_fn: Any) -> list:
        if not isinstance(lst, list):
            raise RuntimeError(f"sort_by expects list, got {type(lst).__name__}")
        # Keys first: a callback inside sorted() recurses through its C frame.
        keys = [
            _builtins._geno_sort_key(self._call_function(key_fn, [x], trusted=True))
            for x in lst
        ]
        return [lst[i] for i in sorted(range(len(lst)), key=keys.__getitem__)]

    def _builtin_print(self, value: Any) -> None:
        """Print a value to the output buffer, and to ``output_sink`` if set.

        Output is NOT written to host stdout: a caller that wants visible
        output reads ``get_output()`` afterwards (the REPL, ``--json``) or
        sets ``output_sink`` to get it as it is printed (``--unsafe``).
        """
        line_end = "\n"
        used = self._output_length + len(line_end)
        output = self._display_within_limit(value, used) + line_end
        _builtins.require_utf8_text("print", output)
        self._output_length += len(output)

        self.output_buffer.append(output)
        if self.output_sink is not None:
            self.output_sink(output)
        return None

    def _display_within_limit(self, value: Any, used: int) -> str:
        """``format_display_value(value)``, if the output limit allows it.

        *used* code points of the limit are taken already. Raises the limit's
        error without rendering what is over it.
        """
        limit = self.sandbox_config.max_output_length - used
        text: str | None
        if isinstance(value, str):
            text = value
        elif isinstance(value, (int, float)):
            text = self._format_value(value)
        else:
            text = _builtins.format_value_within(value, limit, self._check_timeout)
        if text is None or len(text) > limit:
            raise RuntimeLimitError(
                f"Output limit exceeded ({self.sandbox_config.max_output_length} characters)",
                limit="output",
            )
        return text

    def format_result(self, value: Any) -> str:
        """The display of *main*'s result, which may be as long as the output."""
        return self._display_within_limit(value, 0)

    def _format_value(self, value: Any) -> str:
        """Format a value for a diagnostic, quoting strings at every depth."""
        return str(_builtins.format_value(value))

    def format_display_value(self, value: Any) -> str:
        """Format a value for user-facing output, as the backends' `_geno_format` does.

        A top-level String renders unquoted -- ``hi``, not ``"hi"`` -- while a
        String nested inside a container stays quoted (``["a", "b"]``).  The
        distinction matters because ``_format_value`` quotes at every depth,
        which is what a diagnostic wants ("expected \"a\", got \"b\"") and not
        what ``print`` or the CLI's ``=>`` result line wants.

        Keeping the rule in one place is the point: ``print`` applied it
        inline while ``geno run --unsafe``'s result line called
        ``_format_value`` directly, so the same program printed ``=> hi``
        compiled and ``=> "hi"`` interpreted.
        """
        if isinstance(value, str):
            return value
        return self._format_value(value)

    # =========================================================================
    # Program Execution
    # =========================================================================

    def run(
        self,
        program: Program,
        modules: dict[str, "Program"] | None = None,
        execute_main: bool = True,
        dependencies: Collection[str] = (),
        entry: str = "main",
    ) -> Any:
        """
        Execute a Geno program.

        Args:
            program: The program AST
            modules: Optional map of module names to parsed Program ASTs.
            execute_main: Whether to invoke `main` after loading definitions.
            dependencies: The names in *modules* that belong to installed
                packages. Their examples are not verified, nor are those of
                the standard library.
            entry: The function of *program* to invoke instead of `main`.

        Returns:
            The result of the main function, or None

        Raises:
            SandboxTimeout: If execution exceeds timeout
            RuntimeError: For runtime errors
        """
        self._dependencies = frozenset(dependencies)
        self._example_subjects = []
        try:
            return self.run_with_recursion_room(
                lambda: self._run_program(program, modules, execute_main, entry)
            )
        except MemoryError:
            raise self._memory_limit_error() from None

    def run_with_recursion_room(self, body: Callable[[], _T]) -> _T:
        """Run ``body`` with the Python stack this interpreter's depth needs.

        A bare Geno call uses ~4-5 Python frames, but match and contract
        paths chain ~8 (issue #650). 12 gives headroom on every path so the
        Geno-level check fires before Python's RecursionError. A deep limit
        runs on a thread with a matching C stack (execution_limits.py).
        """
        needed = self.max_recursion_depth * 12 + 100

        def with_limit(limit: int) -> _T:
            with _raised_recursion_limit(limit):
                return body()

        return call_with_recursion_room(needed, with_limit, interrupt=self.interrupt)

    def interrupt(self) -> None:
        """Stop a run on another thread at its next step check."""
        self._interrupted = True

    def _run_program(
        self,
        program: Program,
        modules: dict[str, "Program"] | None,
        execute_main: bool,
        entry: str,
    ) -> Any:
        plan = CopyElisionPlan.analyze([program, *(modules or {}).values()])
        # A later program can call the functions of an earlier one (the REPL).
        if not plan.writes_change_one_variable:
            self._needs_deep_copies = True
        self._shares_values = not self._needs_deep_copies
        # Constant initializers execute too, including during imports.
        # Charge initialization, examples and main to one deadline.
        with self._execution_deadline(self.sandbox_config.timeout):
            # Resolve imports first
            entrypoint_main = find_entrypoint_main(program, entry)

            self._note_builtins()
            if modules is not None:
                self._module_parent_env = self._prelude_environment()
                resolved: set[str] = set()
                module_imports: dict[
                    str, tuple[dict[str, Closure], dict[str, FunctionDef]]
                ] = {}
                for defn in program.definitions:
                    if isinstance(defn, ImportStatement):
                        self._resolve_module_import(
                            defn, modules, resolved, module_imports
                        )

            self._bind_module_constants(program, self.global_env)

            # First pass: collect type and function definitions
            for defn in program.definitions:
                if isinstance(defn, TypeDef):
                    # Remove stale constructor entries if type is being redefined
                    old_def = self.type_defs.get(defn.name)
                    if old_def is not None:
                        for v in old_def.variants:
                            self._constructor_to_type.pop(v.name, None)
                    self.type_defs[defn.name] = defn
                    scope = defn._json_constructor_scope or f".{defn.name}"
                    self._scoped_type_defs[scope] = defn
                    for variant in defn.variants:
                        self._constructor_to_type[variant.name] = defn.name
                        field_types_map = dict(variant.fields)
                        for fname, default_expr in variant.field_defaults.items():
                            self._field_default_entries[
                                (scope, variant.name, fname)
                            ] = (
                                default_expr,
                                field_types_map[fname],
                                self.global_env,
                            )
                elif isinstance(defn, FunctionDef):
                    self.functions[defn.name] = defn
                    tail_plan = mark_self_tail_calls(defn)
                    closure = Closure(
                        params=defn.params,
                        body=_function_body(defn),
                        env=self.global_env,
                        name=defn.name,
                        specs=defn.specs,
                        is_async=defn.is_async,
                        display_name=defn.name,
                        tail_snapshots=tail_plan is not None and tail_plan.snapshots,
                    )
                    self.global_env.bind(defn.name, closure)
                    self._example_subjects.append((defn.name, closure))

            # Second pass: process trait impls
            self._bind_trait_methods(program, self.global_env, own=True)

            # Verify examples if enabled. Steps spent verifying examples
            # count against the same max_steps budget as `main` so the
            # advertised bound is a single honest global cap — otherwise
            # adversarial example clauses could do up to max_steps work
            # in verification *and* another max_steps in `main`.
            if self.check_examples:
                output_sink, self.output_sink = self.output_sink, None
                try:
                    self._verify_examples()
                finally:
                    self.output_sink = output_sink
                    # Example output is never program output, even when
                    # verification fails and callers report what was
                    # printed so far (#130).
                    self.example_output_length = self._output_length
                    self.output_buffer.clear()
                    self._output_length = 0

            # Look for a main function
            if execute_main and entrypoint_main is not None:
                main_func = self.global_env.lookup(entry)
                result = self._call_function(
                    main_func, [], location=entrypoint_main.location, trusted=True
                )
                if entrypoint_main.is_async:
                    return self._execute_async_value(result, entrypoint_main.location)
                return result

            return None

    def _resolve_module_import(
        self,
        import_stmt: ImportStatement,
        modules: dict[str, "Program"],
        resolved: set[str],
        module_imports: dict[str, tuple[dict[str, Closure], dict[str, FunctionDef]]],
        import_env: Environment | None = None,
    ) -> None:
        """Resolve an import statement by loading module definitions."""
        if import_env is None:
            import_env = self.global_env
        name = import_stmt.module_name
        if name in resolved:
            if name in module_imports:
                self._apply_module_import(import_stmt, module_imports[name], import_env)
            return
        if name not in modules:
            raise RuntimeError(
                f"Unknown module: '{module_display_name(name)}'",
                import_stmt.location,
            )

        resolved.add(name)
        mod_program = modules[name]
        # Functions retain this module's imports even after another module
        # binds the same alias. Lexical environments also carry the namespace
        # through returned lambdas, callbacks, defaults and nested calls.
        # A module sees builtins, its own definitions and its own imports:
        # nothing the entry program or another importer defines or imports
        # can shadow a builtin the module calls.
        if self._module_parent_env is None:
            self._module_parent_env = self._prelude_environment()
        module_env = ModuleEnvironment(parent=self._module_parent_env)

        # Recursively resolve imports within the module
        for defn in mod_program.definitions:
            if isinstance(defn, ImportStatement):
                if defn.module_name == name:
                    raise RuntimeError(
                        "Circular import detected: module "
                        f"'{module_display_name(name)}' imports itself",
                        defn.location,
                    )
                self._resolve_module_import(
                    defn, modules, resolved, module_imports, module_env
                )

        # Determine if module uses explicit exports
        has_exports = any(
            (
                isinstance(d, (TypeAlias, TypeDef, FunctionDef, ImportStatement))
                and d.exported
            )
            for d in mod_program.definitions
        )

        # Imported function bodies still need private constructors. Visibility
        # is checked by the typechecker; runtime type tables retain all types.
        for defn in mod_program.definitions:
            if isinstance(defn, TypeDef):
                old_def = self.type_defs.get(defn.name)
                if old_def is not None:
                    for v in old_def.variants:
                        self._constructor_to_type.pop(v.name, None)
                self.type_defs[defn.name] = defn
                scope = defn._json_constructor_scope or f"{name}.{defn.name}"
                self._scoped_type_defs[scope] = defn
                for variant in defn.variants:
                    self._constructor_to_type[variant.name] = defn.name
                    field_types_map = dict(variant.fields)
                    for fname, default_expr in variant.field_defaults.items():
                        self._field_default_entries[(scope, variant.name, fname)] = (
                            default_expr,
                            field_types_map[fname],
                            module_env,
                        )

        # Module constants stay private to the module: they are bound in the
        # module's own environment, which its closures capture, and are never
        # added to the importer's scope.
        self._bind_module_constants(mod_program, module_env)

        # Every function belongs to the module's lexical scope, including
        # private helpers and recursive calls. Only public functions enter
        # the namespace and unqualified bindings offered to the importer.
        module_ns: dict[str, Closure] = {}
        module_functions: dict[str, FunctionDef] = {}
        own = name not in self._dependencies and not is_stdlib_program(mod_program)
        # The module's own functions win over its re-exports.
        for defn in sorted(
            mod_program.definitions, key=lambda d: not isinstance(d, ImportStatement)
        ):
            if isinstance(defn, ImportStatement) and defn.exported:
                src_import = module_imports.get(defn.module_name)
                if src_import is None:
                    continue
                src_ns, src_funcs = src_import
                if defn.items is None:
                    for fname, fclosure in src_ns.items():
                        module_ns[fname] = fclosure
                        module_functions[fname] = src_funcs[fname]
                else:
                    for item in defn.items:
                        if item.name in src_ns:
                            local = item.local_name
                            module_ns[local] = src_ns[item.name]
                            module_functions[local] = src_funcs[item.name]
            elif isinstance(defn, FunctionDef):
                tail_plan = mark_self_tail_calls(defn)
                closure = Closure(
                    params=defn.params,
                    body=_function_body(defn),
                    env=module_env,
                    name=defn.name,
                    specs=defn.specs,
                    is_async=defn.is_async,
                    display_name=f"{module_display_name(name)}.{defn.name}",
                    tail_snapshots=tail_plan is not None and tail_plan.snapshots,
                )
                module_env.bind(defn.name, closure)
                if own:
                    self._example_subjects.append(
                        (f"{module_display_name(name)}.{defn.name}", closure)
                    )
                if has_exports and not defn.exported:
                    continue
                module_ns[defn.name] = closure
                module_functions[defn.name] = defn

        # Trait methods called by imported functions must also capture their
        # defining module's constants, helpers and imported namespaces.
        self._bind_trait_methods(mod_program, module_env, own=own)

        module_import = (module_ns, module_functions)
        module_imports[name] = module_import
        self._apply_module_import(import_stmt, module_import, import_env)

    def _bind_trait_methods(
        self, program: Program, env: Environment, *, own: bool
    ) -> None:
        """Register *program*'s impls and bind its trait methods in scope *env*.

        A method is bound under ``Trait.method``, which the typechecker's
        resolution names, and under its own name for a program that was not
        checked, unless a function of the module has that name. *own* says
        whether the examples of its impls are verified.
        """
        signatures = {
            (defn.name, method.name): [param.name for param in method.params]
            for defn in program.definitions
            if isinstance(defn, TraitDef)
            for method in defn.methods
        }
        for (trait_name, method_name), names in signatures.items():
            self._declare_trait_method(env, trait_name, method_name, names)
        for defn in program.definitions:
            if not isinstance(defn, ImplDef):
                continue
            closures = {
                method.name: Closure(
                    params=method.params,
                    body=method.body,
                    env=env,
                    name=method.name,
                    specs=method.specs,
                    display_name=f"{defn.target_type}.{method.name}",
                )
                for method in defn.methods
            }
            self.trait_impls[(defn.trait_name, defn.target_type)] = closures
            if defn._target_scope:
                self._scoped_impls[(defn.trait_name, defn._target_scope)] = closures
            if own:
                # The names `geno test` reports for the same methods.
                prefix = f"{defn.target_type}.{defn.trait_name}"
                self._example_subjects += [
                    (f"{prefix}.{name}", closure) for name, closure in closures.items()
                ]
            constructors = defn._target_constructors
            if constructors is None:
                type_def = self.type_defs.get(defn.target_type)
                variants = type_def.variants if type_def is not None else []
                constructors = tuple(variant.name for variant in variants)
            receivers = (defn._target_scope, *constructors)
            for name, closure in closures.items():
                own_names = [param.name for param in closure.params]
                names = signatures.get((defn.trait_name, name), own_names)
                entry = self._declare_trait_method(env, defn.trait_name, name, names)
                entry.impls.update(dict.fromkeys(receivers, closure))
                bare = env.lookup(name)
                if isinstance(bare, TraitMethod):
                    if not any(known is entry for known in bare.traits):
                        bare.traits.append(entry)
                elif not isinstance(bare, Closure):
                    fallback = None if bare is _UNBOUND else bare
                    env.bind(name, TraitMethod(name, [entry], fallback))

    @staticmethod
    def _declare_trait_method(
        env: Environment, trait_name: str, method_name: str, param_names: list[str]
    ) -> TraitImpls:
        """The impls of one trait method in *env*, binding the method if new."""
        key = f"{trait_name}.{method_name}"
        method = env.bindings.get(key)
        if isinstance(method, TraitMethod):
            return method.traits[0]
        entry = TraitImpls(trait_name, param_names, {})
        env.bind(key, TraitMethod(method_name, [entry]))
        return entry

    def _apply_module_import(
        self,
        import_stmt: ImportStatement,
        module_import: tuple[dict[str, Closure], dict[str, FunctionDef]],
        import_env: Environment,
    ) -> None:
        """Apply an already loaded module using this import statement's shape."""
        module_ns, module_functions = module_import
        if import_stmt.items is not None:
            for item in import_stmt.items:
                if item.name in module_ns:
                    local = item.local_name
                    self.functions[local] = module_functions[item.name]
                    import_env.bind(local, module_ns[item.name])
            return
        ns_name = import_stmt.alias or import_stmt.module_name
        import_env.bind(ns_name, _ModuleNamespace(ns_name, dict(module_ns)))
        if import_stmt.alias is None:
            for func_name, closure in module_ns.items():
                if not binds_unqualified(module_functions[func_name], func_name):
                    continue  # see geno/stdlib_scope.py
                self.functions[func_name] = module_functions[func_name]
                import_env.bind(func_name, closure)

    def _note_builtins(self) -> None:
        for name, value in self.global_env.bindings.items():
            if isinstance(value, BuiltinFunction):
                self._prelude_bindings[name] = value

    def _prelude_environment(self) -> Environment:
        """An environment of builtins only, the parent of every module's scope."""
        self._note_builtins()
        return Environment(bindings=dict(self._prelude_bindings))

    @contextmanager
    def _execution_deadline(self, timeout: float | None) -> Generator[None, None, None]:
        """Apply a cooperative execution deadline for the current call chain.

        The chain's async extern calls also share one event loop."""
        previous_deadline = self._deadline

        with self._extern_event_loop():
            if timeout is None:
                try:
                    yield
                finally:
                    self._deadline = previous_deadline
                return

            deadline = time.perf_counter() + timeout
            if previous_deadline is not None:
                deadline = min(deadline, previous_deadline)

            self._deadline = deadline
            self._check_timeout()
            try:
                yield
                self._check_timeout()
            finally:
                self._deadline = previous_deadline

    def run_deadline(self) -> AbstractContextManager[None]:
        """One time limit for ``run`` and for what the caller does with its result."""
        return self._execution_deadline(self.sandbox_config.timeout)

    @contextmanager
    def _extern_event_loop(self) -> Generator["_ExternEventLoop", None, None]:
        """The event loop of the outermost block, which closes it.

        Compiled Python runs a whole ``main`` in one loop, so a host task or a
        connection that one await leaves open is there for the next."""
        if self._event_loop is not None:
            yield self._event_loop
            return
        self._event_loop = _ExternEventLoop()
        try:
            yield self._event_loop
        finally:
            event_loop, self._event_loop = self._event_loop, None
            event_loop.close()

    @property
    def is_running(self) -> bool:
        """True while a program, or a call of one of its functions, runs."""
        return self._event_loop is not None

    @contextmanager
    def step_allowance(self, steps: int) -> Generator[None, None, None]:
        """Run with a budget of *steps* interpreter steps of its own.

        The step counter starts at 0 and both ``max_steps`` and the cached
        ``_step_limit`` become *steps*, so a step-limit error reports this
        allowance ("Step limit exceeded (200000 steps)"), not an absolute
        count. On exit the previous limits come back and the counter becomes
        the previous count plus the steps used, so ``self.steps`` read before
        and after gives the steps the block used. Property checks give every
        generated call one (proposal 0017).
        """
        saved_steps = self.steps
        saved_max_steps = self.max_steps
        saved_step_limit = self._step_limit
        self.steps = 0
        self.max_steps = steps
        self._step_limit = steps
        try:
            yield
        finally:
            used = self.steps
            self.steps = saved_steps + used
            self.max_steps = saved_max_steps
            self._step_limit = saved_step_limit

    def _check_timeout(self, location: SourceLocation | None = None) -> None:
        """Raise when cooperative execution exceeds the configured deadline."""
        if self._deadline is None:
            return
        if time.perf_counter() <= self._deadline:
            return

        error = SandboxTimeout(
            f"Execution timed out after {self.sandbox_config.timeout} seconds"
        )
        error.location = location
        raise error

    def call_function(
        self,
        func: Any,
        args: list[Any],
        location: SourceLocation | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Call a function with an optional cooperative timeout."""
        with self._execution_deadline(timeout):
            return self._call_function(func, args, location)

    def call_example(self, func: Any, args: list[Any]) -> Any:
        """Make an example's call. An ``Async`` it returns is awaited: an
        example states the value a call resolves to."""
        return self._execute_async_value(self._call_function(func, args), None)

    def expected_value(self, example: ExampleClause, env: Environment) -> Any:
        """The value *example* expects, awaited as ``call_example`` awaits."""
        assert example.output_expr is not None  # a panics example has none
        return self._execute_async_value(
            self.eval_expr(example.output_expr, env), example.location
        )

    def get_output(self) -> str:
        """Get captured output."""
        return "".join(self.output_buffer)

    def clear_output(self) -> None:
        """Clear the output buffer."""
        self.output_buffer.clear()
        self._output_length = 0

    def eval_example_input(self, example: ExampleClause, env: Environment) -> Any:
        """Evaluate an example's inputs, widened as a call's arguments are."""
        return self._eval_stored(example.input_expr, env)

    def _verify_examples(self) -> None:
        """Verify the examples of the program and of the modules it loaded.

        Proposal 0031: however a module is imported, and whatever it exports,
        but not in installed packages or the standard library.
        """
        for name, func in self._example_subjects:
            for example in func.specs.examples if func.specs else ():
                try:
                    # Examples resolve names in the defining module, just like
                    # the function body and its default arguments.
                    example_env = func.env
                    input_val = self.eval_example_input(example, example_env)
                    call_args = example_call_args(
                        input_val,
                        param_count=len(func.params),
                        required_count=sum(
                            1 for param in func.params if param.default_value is None
                        ),
                    )
                    if example.output_expr is None:
                        self._verify_panics_example(name, func, call_args, example)
                        continue
                    expected = self.expected_value(example, example_env)

                    # Call function with input
                    try:
                        actual = self.call_example(func, call_args)
                    except ContractViolationError as violation:
                        explained = _explain_rejection_example(
                            name, expected, violation
                        )
                        if explained is None:
                            raise
                        raise violation.with_message(
                            explained, example.location
                        ) from None

                    # Compare
                    if not self._values_equal(
                        actual, expected, approximate_floats=True
                    ):
                        raise RuntimeError(
                            f"Example verification failed for {name}: "
                            f"expected {self._format_value(expected)}, "
                            f"got {self._format_value(actual)}",
                            example.location,
                            ErrorCode.RUNTIME_EXAMPLE_FAILED,
                        )
                except ReturnException:
                    raise RuntimeError(
                        "Unexpected return in example expression",
                        example.location,
                    )
                except (RuntimeError, SandboxError) as e:
                    self.mark_example_origin(e, example.location)
                    raise

    def mark_example_origin(
        self, error: BaseException, location: SourceLocation | None
    ) -> None:
        """Mark *error*'s stack as raised while verifying the example at *location*.

        The report's outermost frame becomes ``<example>``, positioned at the
        example clause (proposal 0018, section 2). Only a failure of a call
        the example made from the top level has a stack to mark.
        """
        self._mark_origin(error, location, EXAMPLE_ORIGIN)

    def mark_test_origin(self, error: BaseException) -> None:
        """Mark *error*'s stack as raised by a call a ``test`` block made.

        The report's outermost frame becomes ``<test>``, positioned at that
        call in the test body (proposal 0018, section 2). A failure raised
        directly in the test body has no stack, only its location.
        """
        self._mark_origin(error, None, TEST_ORIGIN)

    def _mark_origin(
        self, error: BaseException, location: SourceLocation | None, origin: str
    ) -> None:
        captured = getattr(error, "geno_stack", None)
        if not isinstance(captured, CapturedStack) or self._call_stack:
            return
        captured.locate_entry(0, location)
        if captured.origin is None:
            captured.origin = origin

    def _verify_panics_example(
        self,
        name: str,
        func: Any,
        call_args: list[Any],
        example: ExampleClause,
    ) -> None:
        """Check ``example <inputs> panics "m"``: the call must panic.

        A limit or a host refusal is not a panic: it propagates unchanged, so
        ``geno run`` still reports it with its own code (E501-E503, E499,
        E412). A call that returns, or panics with another message, is E409.
        """
        reason = evaluate_panics_call(
            lambda: self.call_example(func, call_args),
            example.panic_message,
            render=self._format_value,
            reraise_unsatisfying=True,
        )
        if reason is not None:
            raise RuntimeError(
                f"Example verification failed for {name}: {reason}",
                example.location,
                ErrorCode.RUNTIME_EXAMPLE_FAILED,
            )

    def _values_equal(
        self,
        a: Any,
        b: Any,
        _visited: set[tuple[int, int]] | None = None,
        *,
        approximate_floats: bool = False,
    ) -> bool:
        """Check if two values are equal.

        Each element comparison counts as a step so that large structure
        comparisons respect the step budget and cooperative timeout.
        A *_visited* set of ``(id(a), id(b))`` pairs ends the walk of
        circular structures.
        Set *approximate_floats* for example verification, where users expect
        decimal arithmetic examples to tolerate binary floating-point noise.
        """
        equal = self._leaves_equal(a, b, approximate_floats)
        if equal is None:
            visited = set() if _visited is None else _visited
            return bool(
                unwind(self._compare_containers(a, b, visited, approximate_floats))
            )
        return equal

    def _leaves_equal(self, a: Any, b: Any, approximate_floats: bool) -> bool | None:
        """Compare *a* and *b*; ``None`` when they are containers of one kind."""
        self._step()
        # None and () are both Unit
        if a is None or b is None:
            return (a is None or a == ()) and (b is None or b == ())
        if type(a) in (int, float) and type(b) in (int, float):
            if approximate_floats:
                return example_numbers_match(a, b)
            # Int is a subtype of Float in Geno. Equality therefore compares
            # numeric values rather than host-language storage types.
            return bool(a == b)
        if type(a) != type(b):
            return False
        if isinstance(a, _builtins._CONTAINERS):
            return None
        return bool(a == b)

    def _compare_containers(
        self,
        a: Any,
        b: Any,
        visited: set[tuple[int, int]],
        approximate_floats: bool,
    ) -> Any:
        """``_values_equal`` for two containers of one kind, as a walk for
        ``unwind``."""
        if not isinstance(a, tuple):
            # Guard against circular references
            pair = (id(a), id(b))
            if pair in visited:
                return True  # assume equal for cycles
            visited.add(pair)

        pairs: Any
        if isinstance(a, (list, tuple, ArrayValue, VecValue)):
            if len(a) != len(b):
                return False
            if isinstance(a, (ArrayValue, VecValue)):
                pairs = zip(a._elements, b._elements)
            else:
                pairs = zip(a, b)
        elif isinstance(a, (dict, MutableMapValue)):
            left, right = (a, b) if isinstance(a, dict) else (a._data, b._data)
            if left.keys() != right.keys() or _builtins.holds_nan(list(left)):
                return False
            pairs = ((left[key], right[key]) for key in left)
        elif isinstance(a, SetValue):
            return self._sets_equal(a, b, visited, approximate_floats)
        else:
            # Compare the fields themselves: visited must never hold the id of
            # a temporary, which the next temporary may reuse.
            fields, other_fields = a.fields, b.fields
            if a.constructor != b.constructor or fields.keys() != other_fields.keys():
                return False
            pairs = ((fields[name], other_fields[name]) for name in fields)
        for x, y in pairs:
            equal = self._leaves_equal(x, y, approximate_floats)
            if equal is None:
                equal = yield self._compare_containers(
                    x, y, visited, approximate_floats
                )
            if not equal:
                return False
        return True

    def _sets_equal(
        self,
        a: SetValue,
        b: SetValue,
        visited: set[tuple[int, int]],
        approximate_floats: bool,
    ) -> bool:
        if len(a) != len(b):
            return False
        if not approximate_floats:
            return bool(a == b) and not _builtins.holds_nan(a)
        left_items = list(a._data)
        right_items = list(b._data)
        edges: list[list[int]] = []
        for item in left_items:
            candidates = []
            for index, candidate in enumerate(right_items):
                if self._values_equal(
                    item, candidate, set(visited), approximate_floats=True
                ):
                    candidates.append(index)
            edges.append(candidates)

        matched_left_by_right: list[int | None] = [None] * len(right_items)

        def find_match(left_index: int, seen: set[int]) -> bool:
            self._step()
            for right_index in edges[left_index]:
                if right_index in seen:
                    continue
                seen.add(right_index)
                matched_left = matched_left_by_right[right_index]
                if matched_left is None or find_match(matched_left, seen):
                    matched_left_by_right[right_index] = left_index
                    return True
            return False

        return all(find_match(index, set()) for index in range(len(left_items)))

    # =========================================================================
    # Step Budget
    # =========================================================================

    # How often (in steps) the cooperative deadline is polled on the step
    # fast path. Checking time.perf_counter() on every step dominated step
    # cost; every 256th step bounds the extra latency past the deadline to
    # ~256 step durations, and function-call/builtin boundaries still check
    # the deadline on every call (_call_function, call_function).
    _TIMEOUT_POLL_MASK = 0xFF

    def _step(self, location: SourceLocation | None = None) -> None:
        """Increment step counter and check budget."""
        steps = self.steps + 1
        self.steps = steps
        if steps > self._step_limit or not (steps & self._TIMEOUT_POLL_MASK):
            self._step_checks(location)

    def _step_checks(self, location: SourceLocation | None = None) -> None:
        """Step slow path: poll the cooperative deadline, enforce the budget.

        The timeout check stays ahead of the step-limit raise so an expired
        deadline reports as a timeout, matching the pre-fast-path order.
        """
        self._check_timeout(location)
        if self._interrupted:
            raise KeyboardInterrupt
        if self.max_steps is not None and self.steps > self.max_steps:
            error = StepLimitExceeded(f"Step limit exceeded ({self.max_steps} steps)")
            error.location = location
            raise error

    # =========================================================================
    # Expression Evaluation
    # =========================================================================

    def eval_expr(self, expr: Expression, env: Environment) -> Any:
        """Evaluate an expression and return its value."""
        # Inlined _step fast path: the location lookup and slow-path call
        # are only needed when the budget is exhausted or the deadline poll
        # is due.
        steps = self.steps + 1
        self.steps = steps
        if steps > self._step_limit or not (steps & self._TIMEOUT_POLL_MASK):
            self._step_checks(getattr(expr, "location", None))

        # Recursion depth is checked in _eval_function_call where it
        # matters (before each call).  Checking here on every expression
        # was redundant and added overhead for non-call expressions.

        # Exact-type dispatch: AST nodes inherit from an ABC, so isinstance
        # chains pay ABCMeta.__instancecheck__ per test; a type-keyed table
        # is O(1). Subclasses of node types resolve through the MRO fallback.
        handler = _EXPR_DISPATCH.get(expr.__class__)
        if handler is None:
            handler = _dispatch_via_mro(_EXPR_DISPATCH, expr)
            if handler is None:
                raise RuntimeError(
                    f"Unknown expression type: {type(expr).__name__}", expr.location
                )
        return handler(self, expr, env)

    def _eval_integer_literal(self, expr: IntegerLiteral, env: Environment) -> Any:
        self._check_integer_bits(expr.value, expr.location)
        # An Int literal in a Float position is a Float value; without this
        # the interpreter and compiled Python printed `3` where the JS
        # backend printed `3.0` for the same program.
        return _promote_int_to_expected_float(
            expr.value, getattr(expr, "_expected_runtime_type", None)
        )

    def _eval_float_literal(self, expr: FloatLiteral, env: Environment) -> Any:
        return expr.value

    def _eval_string_literal(self, expr: StringLiteral, env: Environment) -> Any:
        self._check_collection_size("String", len(expr.value), expr.location)
        return expr.value

    def _eval_boolean_literal(self, expr: BooleanLiteral, env: Environment) -> Any:
        return expr.value

    def _eval_fstring(self, expr: FStringExpr, env: Environment) -> str:
        parts = []
        limit = self.sandbox_config.max_collection_size
        size = 0
        for part in expr.parts:
            if not isinstance(part, str):
                value = self.eval_expr(part, env)
                part = self._interpolated_text(value, expr.location)
            size += len(part)
            if size > limit:
                raise RuntimeLimitError(
                    f"String size exceeds limit ({size} > {limit})",
                    expr.location,
                    limit="collection size",
                )
            if part:
                parts.append(part)
        return "".join(parts)

    def _interpolated_text(self, value: Any, location: SourceLocation | None) -> str:
        try:
            return self._builtin_stringify_value(value)
        except RecursionError:
            raise self._host_depth_error("an f-string", location) from None

    def _eval_list_literal(self, expr: ListLiteral, env: Environment) -> list:
        self._check_collection_size("List", len(expr.elements), expr.location)
        list_result = [self.eval_expr(e, env) for e in expr.elements]
        # Widen evaluated Int expressions as well as literals.
        return list(map(_promote_stored, list_result, expr.elements))

    def _eval_map_literal(self, expr: MapLiteral, env: Environment) -> dict:
        result: dict[Any, Any] = {}
        for entry in expr.entries:
            key = self._eval_stored(entry.key, env)
            value = self._eval_stored(entry.value, env)
            if key not in result:
                self._check_collection_size("Map", len(result) + 1, expr.location)
            result[key] = value
        return result

    def _eval_typed_hole(self, expr: TypedHole, env: Environment) -> Any:
        raise RuntimeError(
            f"Typed hole '?{expr.name}' has not been filled", expr.location
        )

    def _eval_identifier(self, expr: Identifier, env: Environment) -> Any:
        """Evaluate an identifier."""
        if expr._trait is not None:
            value = self._module_scope(env).lookup(f"{expr._trait}.{expr.name}")
            if value is not _UNBOUND:
                if expr._trait_result_promotion is not None:
                    value = replace(value, result_shape=expr._trait_result_promotion)
                return value
        elif expr._builtin_callee:
            return self._prelude_bindings[expr.name]
        elif expr._global_callee:
            env = self._module_scope(env)
        value = env.lookup(expr.name)
        if value is _UNBOUND:
            raise RuntimeError(f"Undefined variable: {expr.name}", expr.location)
        return _unshared_part(value) if expr._reads_snapshot else value

    def _module_scope(self, env: Environment) -> Environment:
        """The top-level scope of the module whose code runs in *env*."""
        while env.parent is not None and env.parent is not self._module_parent_env:
            env = env.parent
        return env

    def _eval_type_identifier(self, expr: TypeIdentifier, env: Environment) -> Any:
        """Evaluate a type identifier (nullary constructor)."""
        ctor_name = expr._resolved_constructor or expr.name
        # Check if it's a nullary constructor
        for type_def in (*self._scoped_type_defs.values(), *self.type_defs.values()):
            for variant in type_def.variants:
                if variant.name == ctor_name and not variant.fields:
                    return ConstructorValue(ctor_name, {}, expr._constructor_scope)

        raise RuntimeError(f"Unknown constructor: {expr.name}", expr.location)

    def _eval_binary_op(self, expr: BinaryOp, env: Environment) -> Any:
        """Evaluate a binary operation."""
        operator = expr.operator
        if operator == SLICE_OPERATOR:
            target = self.eval_expr(expr.left, env)
            start, stop = (
                None if bound is None else self.eval_expr(bound, env)
                for bound in slice_bounds(expr)
            )
            if not isinstance(target, (list, str, bytes)):
                raise RuntimeError(
                    "A slice takes a List, a String, or Bytes", expr.location
                )
            # Python's slicing is the rule: a negative bound counts from the
            # end and one past either end is clamped. Strings slice by code
            # point, like indexing.
            return target[start:stop]
        if operator == FORMAT_OPERATOR:
            value = self.eval_expr(expr.left, env)
            spec_text = cast(StringLiteral, expr.right).value
            kind = expr._resolved_builtin_name or runtime_kind(spec_text, value)
            if kind == "text" and not isinstance(value, str):
                value = self._interpolated_text(value, expr.location)
            try:
                return format_value(value, spec_text, kind)
            except ValueError as error:
                raise RuntimeError(str(error), expr.location) from error
        if operator == "and":
            left = self.eval_expr(expr.left, env)
            if not left:
                return False
            return bool(self.eval_expr(expr.right, env))

        if operator == "or":
            left = self.eval_expr(expr.left, env)
            if left:
                return True
            return bool(self.eval_expr(expr.right, env))

        if expr._resolved_builtin_name == "concat":
            # List + List: the operands are concat's arguments, widened like
            # any Int list passed where a Float list is expected.
            return self._call_function(
                self._builtin_functions["concat"],
                [
                    self._eval_argument(expr.left, env),
                    self._eval_argument(expr.right, env),
                ],
                expr.location,
                trusted=True,
            )

        left = self.eval_expr(expr.left, env)
        right = self.eval_expr(expr.right, env)

        if operator == "in":
            return self._call_function(
                self._builtin_functions[_membership_builtin(expr, right)],
                [right, left],
                expr.location,
                trusted=True,
            )

        op_func = _BINOP_FUNCS.get(operator)
        if op_func is None:
            raise RuntimeError(f"Unknown operator: {operator}", expr.location)

        try:
            result = op_func(self, expr, left, right)
        except RecursionError:
            raise self._host_depth_error(f"'{operator}'", expr.location) from None
        except ZeroDivisionError:
            raise RuntimeError(
                f"Division by zero: cannot compute {self._format_value(left)} {operator} {self._format_value(right)}",
                expr.location,
            )
        except OverflowError as e:
            if operator == "**":
                # A Float power outside the host's range: JavaScript gives
                # Infinity here, so it is a limit of the host, not a panic.
                raise RuntimeLimitError(
                    "Exponentiation result too large",
                    expr.location,
                    limit="numeric range",
                )
            raise RuntimeError(str(e), expr.location)
        except (TypeError, ValueError) as e:
            raise RuntimeError(str(e), expr.location)

        # Guard against integer arithmetic bombs (e.g. acc * acc on huge ints)
        max_bits = self.sandbox_config.max_integer_bits
        if isinstance(result, complex):
            raise RuntimeError(
                "Exponentiation result is not a real number",
                expr.location,
            )
        if isinstance(result, int) and result.bit_length() > max_bits:
            raise RuntimeLimitError(
                f"Integer exceeds maximum size ({result.bit_length()} bits)",
                expr.location,
                limit="integer size",
            )

        return result

    def _eval_unary_op(self, expr: UnaryOp, env: Environment) -> Any:
        """Evaluate a unary operation."""
        operand = self.eval_expr(expr.operand, env)

        if expr.operator == "-":
            return -operand
        elif expr.operator == "not":
            return not operand
        elif expr.operator == "~":
            result = ~operand
            self._check_value_size(result, expr.location)
            return result

        raise RuntimeError(f"Unknown unary operator: {expr.operator}", expr.location)

    def _eval_function_call(self, expr: FunctionCall, env: Environment) -> Any:
        """Evaluate a function call."""
        if expr._json_codec is not None:
            return self._eval_typed_json(expr, env)

        func = self.eval_expr(expr.function, env)

        # Handle named arguments by reordering them to match parameter order
        # (plain loop: a generator expression here costs a frame per call)
        has_named_args = False
        for call_arg in expr.arguments:
            if call_arg.name:
                has_named_args = True
                break
        if has_named_args:
            if isinstance(func, Closure):
                param_names = [p.name for p in func.params]
                args = self._reorder_named_args(
                    expr.arguments, param_names, env, expr.location
                )
            elif isinstance(func, BuiltinFunction):
                param_names = func.param_names
                args = self._reorder_named_args(
                    expr.arguments, param_names, env, expr.location
                )
                # A builtin sees an omitted optional parameter as a shorter
                # argument list.
                while args and args[-1] is _UNFILLED:
                    args.pop()
                for name, arg in zip(param_names, args):
                    if arg is _UNFILLED:
                        raise RuntimeError(
                            f"Missing argument for parameter '{name}'",
                            expr.location,
                        )
            elif isinstance(func, TraitMethod):
                func, args = self._named_trait_call(func, expr, env)
            else:
                # Named args not supported for other callable types
                raise RuntimeError(
                    "Named arguments are only supported for direct function calls, "
                    "not for lambda expressions or function values",
                    expr.location,
                )
        else:
            args = [self._eval_argument(arg.value, env) for arg in expr.arguments]

        if expr._self_tail_call:
            # The frame of the function this call is in restarts with these
            # arguments (proposal 0022); see _call_function.
            raise TailCallException(args, expr.location)
        return self._call_function(func, args, expr.location, trusted=True)

    def _named_trait_call(
        self, method: TraitMethod, expr: FunctionCall, env: Environment
    ) -> tuple[Any, list[Any]]:
        """The function and arguments of a trait method call that names some.

        The names are those of the trait's signature; an impl may rename its
        parameters.
        """
        written = [
            (arg.name, self._eval_argument(arg.value, env)) for arg in expr.arguments
        ]
        for entry in method.traits:
            try:
                args = self._reorder_evaluated_args(
                    written, entry.param_names, expr.location
                )
            except RuntimeError:
                continue
            candidate = TraitMethod(method.name, [entry])
            impl = self._find_trait_impl(candidate, args[:1])
            if impl is not None:
                return impl, args
        fallback = method.fallback
        if isinstance(fallback, (Closure, BuiltinFunction)):
            names = (
                [param.name for param in fallback.params]
                if isinstance(fallback, Closure)
                else fallback.param_names
            )
            return fallback, self._reorder_evaluated_args(written, names, expr.location)
        return method, [value for _, value in written]

    def _find_trait_impl(self, method: TraitMethod, args: list[Any]) -> Closure | None:
        """The implementation a call of *method* with *args* runs, if any."""
        if not args or not isinstance(args[0], ConstructorValue):
            return None
        # The type's own scope first: another module's type or constructor may
        # have the same name. Then by name, for a value that has no scope. A
        # bound of an imported generic function names its trait: the impl may
        # be the calling module's, so not only this module's impls count.
        if scope := args[0].scope:
            for entry in method.traits:
                if scope in entry.impls:
                    return entry.impls[scope]
            for entry in method.traits:
                impls = self._scoped_impls.get((entry.trait, scope), {})
                if method.name in impls:
                    return impls[method.name]
        constructor = args[0].constructor
        for entry in method.traits:
            if constructor in entry.impls:
                return entry.impls[constructor]
        type_name = self._constructor_to_type.get(constructor, constructor)
        for entry in method.traits:
            impls = self.trait_impls.get((entry.trait, type_name), {})
            if method.name in impls:
                return impls[method.name]
        return None

    def _eval_typed_json(self, expr: FunctionCall, env: Environment) -> Any:
        """`json_decode`, `json_encode` or `json_encode_pretty` (proposal 0021).

        The typechecker left the codec of the call's type on the call. The
        walk is the compiled Python runtime's, over this interpreter's values
        and its own size-limited builtins.
        """
        import builtins as _python

        from . import typed_json

        name = cast(str, expr._resolved_builtin_name)
        builtin = self._builtin_functions[name]
        arguments = self._reorder_named_args(
            expr.arguments, builtin.param_names, env, expr.location
        )
        self._step()
        bound = {key: value.func for key, value in self._builtin_functions.items()}
        try:
            if name == "json_decode":
                result = typed_json.decode(
                    bound,
                    arguments[0],
                    expr._json_codec,
                    check_size=lambda size: self._check_collection_size(
                        "Decoded JSON", size, expr.location
                    ),
                    step=lambda: self._step(expr.location),
                    default_value=self._eval_field_default,
                )
            else:
                indent = arguments[1] if name == "json_encode_pretty" else None
                result = typed_json.encode(
                    bound,
                    arguments[0],
                    expr._json_codec,
                    indent,
                    check_size=lambda size: self._check_collection_size(
                        "String", size, expr.location
                    ),
                    step=lambda: self._step(expr.location),
                )
        except (RuntimeError, SandboxError) as error:
            self._locate_builtin_failure(error, expr.location)
            raise
        except _python.RuntimeError as error:
            # The shared walk raises the host's error type.
            raise RuntimeError(str(error), expr.location) from None
        self._check_collection_limits([result], expr.location)
        self._check_timeout(expr.location)
        return result

    def _reorder_named_args(
        self,
        call_args: list[CallArg],
        param_names: list[str],
        env: Environment,
        location: SourceLocation | None,
    ) -> list[Any]:
        """Reorder arguments based on named parameters.

        Returns the full-length result array with _UNFILLED sentinels for
        positions that were not provided — _call_function fills those from
        default values, preserving correct positional mapping.
        """
        evaluated = [
            (arg.name, self._eval_argument(arg.value, env)) for arg in call_args
        ]
        return self._reorder_evaluated_args(evaluated, param_names, location)

    def _eval_stored(self, expr: Expression, env: Environment) -> Any:
        """Evaluate a value for a field or an item, widened for its type."""
        return _promote_stored(self.eval_expr(expr, env), expr)

    def _eval_argument(self, expr: Expression, env: Environment) -> Any:
        """Snapshot a value argument and widen Ints bound to Float slots (#137)."""
        value = self.eval_expr(expr, env)
        shape = expr._float_promotion
        if shape is not None and shape is not FLOAT_PROMOTION_UNKNOWN:
            value = _promote_value_of(expr, value, shape)
        return self._passed_value(value, expr._resolved_type)

    def _passed_value(self, value: Any, type_hint: Type | None) -> Any:
        if self._shares_values:
            return value
        return _snapshot_call_argument(value, type_hint)

    def _reorder_evaluated_args(
        self,
        evaluated_args: list[tuple[str | None, Any]],
        param_names: list[str],
        location: SourceLocation | None,
    ) -> list[Any]:
        """Reorder already-evaluated arguments based on named parameters."""
        result: list[Any] = [_UNFILLED] * len(param_names)
        used_positions: set[int] = set()
        positional_index = 0

        for arg_name, arg_value in evaluated_args:
            if arg_name is not None:
                if arg_name not in param_names:
                    raise RuntimeError(f"Unknown parameter name: {arg_name}", location)
                pos = param_names.index(arg_name)
                if pos in used_positions:
                    raise RuntimeError(
                        f"Duplicate argument for parameter: {arg_name}", location
                    )
                result[pos] = arg_value
                used_positions.add(pos)
            else:
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index >= len(param_names):
                    raise RuntimeError("Too many positional arguments", location)
                result[positional_index] = arg_value
                used_positions.add(positional_index)
                positional_index += 1

        return result

    def _check_collection_limits(
        self,
        roots: list[Any],
        location: SourceLocation | None,
    ) -> None:
        """Enforce ``max_collection_size`` on every reachable container.

        For values that come from outside the program: a host's arguments, and
        what a host function or a parsing builtin returns. A value the program
        makes is checked as it is made or grown, so inside the program
        ``_check_value_size`` is enough; walking a whole collection at each
        call would make a loop over it quadratic.

        The previous implementation only inspected the top-level builtin
        arguments and return value, so nested containers (e.g. a small outer
        list holding a million-element inner list) could exceed the sandbox
        limit. Walk the reachable graph depth-first, tracking visited object
        ids to handle cyclic structures in ``Vec`` / ``MutableMap`` / etc.

        Regression for #661 / F-0026.

        Scalar-only root sets (the common case for function arguments and
        return values) are handled without allocating the visited set and
        work stack; any container or unrecognised root falls through to
        the full reachability walk.
        """
        max_bits = self.sandbox_config.max_integer_bits
        size_limit = self.sandbox_config.max_collection_size
        for value in roots:
            t = type(value)
            if t is int:
                if value.bit_length() > max_bits:
                    self._check_integer_bits(value, location)
            elif t is str:
                if len(value) > size_limit:
                    self._check_collection_size("String", len(value), location)
            elif t is bytes:
                if len(value) > size_limit:
                    self._check_collection_size("Bytes", len(value), location)
            elif not (t is bool or t is float or value is None):
                break
        else:
            return

        # A constructor value changes only through a field assignment, which
        # clears its mark, so once everything it reaches is known to fit these
        # limits it needs no walking again. That holds only while no mutable
        # container is reachable; those grow in place.
        # Without this, building or passing a linked structure re-walks it
        # at every call and costs quadratic time.
        limits = (size_limit, max_bits)
        constructors: list[ConstructorValue] = []
        saw_mutable = False
        visited: set[int] = set()
        stack: list[Any] = list(roots)
        while stack:
            value = stack.pop()
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                self._check_integer_bits(value, location)
                continue

            value_id = id(value)
            if value_id in visited:
                continue

            if isinstance(value, ConstructorValue):
                visited.add(value_id)
                if value._limits_checked != limits:
                    constructors.append(value)
                    stack.extend(value.fields.values())
                continue
            if isinstance(value, (MutableMapValue, SetValue, VecValue, ArrayValue)):
                saw_mutable = True

            if isinstance(value, MutableMapValue):
                visited.add(value_id)
                size = len(value)
                kind = "MutableMap"
            elif isinstance(value, dict):
                visited.add(value_id)
                size = len(value)
                kind = "Map"
            elif isinstance(value, SetValue):
                visited.add(value_id)
                size = len(value)
                kind = "Set"
            elif isinstance(value, VecValue):
                visited.add(value_id)
                size = len(value)
                kind = "Vec"
            elif isinstance(value, ArrayValue):
                visited.add(value_id)
                size = len(value)
                kind = "Array"
            elif isinstance(value, list):
                visited.add(value_id)
                size = len(value)
                kind = "List"
            elif isinstance(value, tuple):
                visited.add(value_id)
                size = len(value)
                kind = "Tuple"
            elif isinstance(value, str):
                visited.add(value_id)
                size = len(value)
                kind = "String"
            elif isinstance(value, bytes):
                visited.add(value_id)
                size = len(value)
                kind = "Bytes"
            else:
                continue

            self._check_collection_size(kind, size, location)

            if isinstance(value, (list, tuple)):
                stack.extend(value)
            elif isinstance(value, (ArrayValue, VecValue)):
                stack.extend(value._elements)
            elif isinstance(value, SetValue):
                stack.extend(value._data)
            elif isinstance(value, MutableMapValue):
                stack.extend(value._data.keys())
                stack.extend(value._data.values())
            elif isinstance(value, dict):
                stack.extend(value.keys())
                stack.extend(value.values())

        if not saw_mutable:
            for constructor in constructors:
                object.__setattr__(constructor, "_limits_checked", limits)

    def _check_value_size(self, value: Any, location: SourceLocation | None) -> None:
        """Enforce the limits on *value* itself, not on what it holds."""
        kind = _SIZED_KINDS.get(type(value))
        if kind is None:
            return
        if kind == "Int":
            if value.bit_length() > self.sandbox_config.max_integer_bits:
                self._check_integer_bits(value, location)
        elif len(value) > self.sandbox_config.max_collection_size:
            self._check_collection_size(kind, len(value), location)

    def _check_collection_size(
        self, kind: str, size: int, location: SourceLocation | None
    ) -> None:
        """Raise when a known collection size exceeds the sandbox limit."""
        limit = self.sandbox_config.max_collection_size
        if size > limit:
            raise RuntimeLimitError(
                f"{kind} size exceeds limit ({size} > {limit})",
                location,
                limit="collection size",
            )

    def _check_integer_bits(self, value: int, location: SourceLocation | None) -> None:
        """Raise when an integer value exceeds the sandbox bit-length limit."""
        limit = self.sandbox_config.max_integer_bits
        if value.bit_length() > limit:
            raise RuntimeLimitError(
                f"Integer exceeds maximum size ({value.bit_length()} bits)",
                location,
                limit="integer size",
            )

    def _call_function(
        self,
        func: Any,
        args: list[Any],
        location: SourceLocation | None = None,
        trusted: bool = False,
    ) -> Any:
        """Call a function with arguments.

        Tracks recursion depth so that calls originating from builtins
        (map, filter, fold, etc.) are counted towards the depth limit.

        *trusted* says that the running program made the arguments, so what
        they hold is within the collection limits. A host's are walked.
        """
        self._check_timeout(location)
        if not trusted and self._shares_values:
            # The host can change what it passes and what it is given, which
            # other bindings of the program may share.
            self._check_collection_limits(args, location)
            args = [copy_value(arg) for arg in args]
            return copy_value(self._call_function(func, args, location, trusted=True))
        if isinstance(func, Closure):
            if self.call_depth >= self.max_recursion_depth:
                # RecursionLimitError is a SandboxError rather than a
                # GenoRuntimeError: hosts report it as a resource limit.
                raise self._recursion_limit_error(location)
            self.call_depth += 1
            try:
                args = self._bind_call_arguments(func, args, location, trusted)

                # For async functions, return an AsyncValue instead of executing
                if func.is_async:
                    return AsyncValue(func, list(args))

                # A self tail call restarts the loop below with new arguments,
                # so the logical calls of a tail-recursive function share one
                # frame and one unit of recursion depth (proposal 0022).
                # ``replaced`` counts the calls a tail call has replaced, and
                # ``waiting`` holds those whose ``ensures`` checks need their
                # own bindings, innermost last.
                replaced = 0
                tail_location: SourceLocation | None = None
                waiting: list[tuple[Environment, list[Any]]] | None = None
                # A lambda's entry has no name: it is not a report frame
                # (proposal 0018), but it keeps the stack depth honest.
                entry = (func.display_name or func.name, location)
                while True:
                    self._call_stack.append(entry)
                    try:
                        if replaced:
                            # The next logical call starts inside this frame,
                            # so a failure binding its arguments is located
                            # at the tail call.
                            self._check_timeout(tail_location)
                            args = self._bind_call_arguments(
                                func, args, tail_location, trusted=True
                            )

                        # Create new environment with parameters bound
                        # (immutable binds are plain dict entries, so build the
                        # frame directly instead of child() plus bind() per param)
                        call_env = Environment(
                            {param.name: arg for param, arg in zip(func.params, args)},
                            parent=func.env,
                        )

                        # Check preconditions (requires clauses). An empty
                        # SpecBlock is truthy — gate on the clause list so
                        # spec-free functions skip the check call entirely.
                        specs = func.specs
                        if specs is not None and specs.requires:
                            if replaced:
                                self._check_replaced_call(
                                    replaced, self._check_requires, func, call_env, args
                                )
                            else:
                                self._check_requires(func, call_env, args)

                        # Execute body
                        try:
                            block_env = call_env
                            for stmt in func.body:
                                self.exec_stmt(stmt, block_env)
                                while block_env.rest is not None:
                                    block_env = block_env.rest
                            result = ()  # No explicit return (Unit)
                        except ReturnException as ret:
                            result = ret.value
                        except TailCallException as tail:
                            if func.tail_snapshots:
                                if waiting is None:
                                    waiting = []
                                waiting.append((call_env, args))
                            args = tail.arguments
                            tail_location = tail.location
                            replaced += 1
                            continue
                        except PropagateException as prop:
                            result = prop.value
                        except BreakException:
                            raise RuntimeError("'break' outside of loop", location)
                        except ContinueException:
                            raise RuntimeError("'continue' outside of loop", location)

                        # Check postconditions (ensures clauses); gated on the
                        # clause list — _check_ensures allocates an environment
                        # even when there is nothing to check.
                        if specs is not None and specs.ensures:
                            if replaced:
                                self._check_replaced_call(
                                    replaced,
                                    self._check_ensures,
                                    func,
                                    call_env,
                                    result,
                                    args,
                                )
                                # Each call a tail call replaced returns this
                                # result too: check them innermost first.
                                while waiting:
                                    earlier_env, earlier_args = waiting.pop()
                                    self._check_replaced_call(
                                        len(waiting),
                                        self._check_ensures,
                                        func,
                                        earlier_env,
                                        result,
                                        earlier_args,
                                    )
                            else:
                                self._check_ensures(func, call_env, result, args)

                        self._check_value_size(result, location)
                        self._check_timeout(location)
                        return result
                    except (RuntimeError, SandboxError) as e:
                        # The first Geno frame a failure unwinds captures the
                        # stack, once per failure (proposal 0018). Reports bound
                        # and name it later; outer handlers may still locate a
                        # callback's entry (see the builtin branch below).
                        if e.geno_stack is None:
                            e.geno_stack = CapturedStack(
                                list(self._call_stack), e.location
                            )
                        raise
                    finally:
                        self._call_stack.pop()
            finally:
                self.call_depth -= 1

        elif isinstance(func, BuiltinFunction):
            if func.arity >= 0 and len(args) != func.arity:
                raise RuntimeError(
                    f"Builtin {func.name} expects {func.arity} arguments, got {len(args)}",
                    location,
                )
            if trusted:
                for arg in args:
                    self._check_value_size(arg, location)
            else:
                skip = 1 if func.name in _INCREMENTAL_MUTATION_BUILTINS else 0
                self._check_collection_limits(args[skip:], location)
            self._step()
            implementation = func.func
            from_host = func.result_parts == "host"
            try:
                if from_host and self._shares_values:
                    args = [copy_value(arg) for arg in args]
                # Python runs a bound method called as ``method(*args)`` in a
                # new C frame, and its C recursion limit would stop nested
                # callbacks far short of ``max_recursion_depth``.
                if type(implementation) is MethodType:
                    result = implementation.__func__(implementation.__self__, *args)
                else:
                    result = implementation(*args)
                if result is None:
                    result = ()
                elif from_host and self._shares_values:
                    result = copy_value(result)
            # These arms run only once a builtin has failed, so a successful
            # call pays nothing for them (proposal 0018).
            except SandboxError as e:
                self._locate_builtin_failure(e, location)
                raise
            except RuntimeError as e:
                # A builtin (panic, unwrap, a denial stub, a host policy
                # wrapper) does not know its call site: report the call.
                # Locating in place keeps the error's type, code, message and
                # the trusted denial tags the isolated `geno run` hint reads
                # (proposal 0013).
                self._locate_builtin_failure(e, location)
                raise
            except RecursionError:
                # A limit, not a panic: Python's own stack ran out first, in a
                # callback or in the builtin itself.
                raise self._host_depth_error(func.name, location) from None
            except MemoryError:
                raise self._memory_limit_error(location) from None
            except _python.RuntimeError as e:
                # How a host callback (geno/_serve.py, an embedder's) reports
                # a refusal or a failure. Chained for GENO_TRACEBACK=host.
                raise RuntimeError(str(e), location) from e
            except _EXPECTED_BUILTIN_ERRORS as e:
                # Ordinary user-facing error from a builtin (bad argument,
                # arithmetic, lookup): surface as a Geno runtime error with no
                # Python traceback, as before.
                raise RuntimeError(str(e), location) from None
            except Exception as e:
                # An unexpected exception type reaching here is an internal
                # builtin/interpreter defect, not a user-program error. It is
                # still collapsed to a user-style error (unchanged surface
                # behavior), but log it with its traceback first so the bug is
                # diagnosable instead of vanishing silently (M-12).
                logger.exception(
                    "Internal error in builtin %r at %s: %s",
                    func.name,
                    location,
                    e,
                )
                raise RuntimeError(str(e), location) from None
            if from_host:
                # A host can also have changed a reference it was passed.
                self._check_collection_limits([result, *args], location)
            elif func.result_parts == "new":
                self._check_collection_limits([result], location)
            else:
                self._check_value_size(result, location)
                if func.result_parts == "pairs" and result:
                    self._check_value_size(result[0], location)
                if type(result) is ConstructorValue:
                    for part in result.fields.values():
                        self._check_value_size(part, location)
            self._check_timeout(location)
            return result

        elif isinstance(func, TraitMethod):
            impl = self._find_trait_impl(func, args) or func.fallback
            if impl is None:
                receiver = args[0] if args else None
                if isinstance(receiver, ConstructorValue):
                    constructor = receiver.constructor
                    type_name = self._constructor_to_type.get(constructor, constructor)
                else:
                    type_name = type(receiver).__name__
                raise RuntimeError(
                    f"No trait implementation of '{func.name}' for type '{type_name}'",
                    location,
                )
            result = self._call_function(impl, args, location, trusted)
            return _promote_to_float_shape(result, func.result_shape)

        elif isinstance(func, PromotedFunction):
            args = [
                _promote_to_float_shape(arg, shape, func.enclosing)
                for arg, shape in zip(args, func.parameters)
            ]
            result = self._call_function(func.function, args, location, trusted)
            return _promote_to_float_shape(result, func.result, func.enclosing)

        else:
            raise RuntimeError(
                f"Cannot call non-function: {type(func).__name__}", location
            )

    @staticmethod
    def _check_replaced_call(
        depth: int, check: Callable[..., None], *args: Any
    ) -> None:
        """Run a contract *check* for a logical call *depth* tail calls deep.

        A violation records the depth it was raised at, and a self tail call
        does not deepen the stack. Counting the calls it replaced keeps a
        violation in a later logical call from looking like one in the first:
        an example or a generated input is rejected only by its own call.
        """
        try:
            check(*args)
        except ContractViolationError as violation:
            if violation.call_depth is not None:
                violation.call_depth += depth
            raise

    def _bind_call_arguments(
        self,
        func: Closure,
        args: list[Any],
        location: SourceLocation | None,
        trusted: bool,
    ) -> list[Any]:
        """The values *func*'s parameters take for a call made with *args*.

        Fills defaults, widens Ints bound to Float parameters and enforces
        the collection limits (see ``_call_function``). Runs while the invocation
        counts toward the recursion limit, so a recursive default raises a
        Geno error instead of escaping as a host-language RecursionError.
        """
        if len(args) < len(func.params):
            # Trailing args omitted — append defaults
            filled_args = list(args)
            for i in range(len(args), len(func.params)):
                if func.params[i].default_value is not None:
                    default = func.params[i].default_value
                    assert default is not None
                    filled_args.append(
                        self._eval_default_argument(func, default, location)
                    )
                else:
                    break
            args = filled_args
        # Handle _UNFILLED sentinels from named-arg reordering
        for i, arg in enumerate(args):
            if arg is _UNFILLED:
                if func.params[i].default_value is not None:
                    default = func.params[i].default_value
                    assert default is not None
                    args[i] = self._eval_default_argument(func, default, location)
                else:
                    raise RuntimeError(
                        f"Missing argument for parameter '{func.params[i].name}'",
                        location,
                    )

        if len(args) != len(func.params):
            raise RuntimeError(
                f"Expected {len(func.params)} arguments, got {len(args)}",
                location,
            )

        # A contravariant function alias can advertise Int arguments
        # while the actual closure accepts Float. Use the closure's
        # parameter types at this boundary, including callbacks and
        # deferred async calls that have no direct call-site coercion.
        args = [
            _promote_int_to_expected_float(
                arg,
                param._resolved_type or param.param_type,
            )
            for param, arg in zip(func.params, args)
        ]
        if trusted:
            for arg in args:
                self._check_value_size(arg, location)
        else:
            self._check_collection_limits(args, location)
        return args

    def _eval_default_argument(
        self, func: Closure, default: Expression, location: SourceLocation | None
    ) -> Any:
        """Evaluate one of *func*'s default parameter values for a call at *location*.

        The default belongs to the callee (both compiled backends evaluate
        it inside the callee's body), so it runs inside the callee's stack
        entry: a failure reports the caller at the call and the callee at
        the default expression (proposal 0018, section 2). Only a call that
        omits an argument with a default pays for the entry.
        """
        self._call_stack.append((func.display_name or func.name, location))
        try:
            return self._eval_argument(default, func.env)
        except (RuntimeError, SandboxError) as e:
            if e.geno_stack is None:
                e.geno_stack = CapturedStack(list(self._call_stack), e.location)
            raise
        finally:
            self._call_stack.pop()

    def _recursion_limit_error(
        self, location: SourceLocation | None
    ) -> RecursionLimitError:
        """The limit error for a call at *location* that would go too deep."""
        error = RecursionLimitError(
            f"Maximum recursion depth exceeded ({self.max_recursion_depth}). "
            f"Check for infinite recursion or increase the limit."
        )
        error.location = location
        return error

    @staticmethod
    def _host_depth_error(
        operation: str, location: SourceLocation | None
    ) -> RecursionLimitError:
        """The limit error for an *operation* that ran out of host stack.

        Comparing, hashing and formatting recurse into a value, which can be
        nested deeper than any call was, and a builtin's callback can recurse.
        """
        error = RecursionLimitError(
            f"Maximum recursion depth exceeded in {operation}. "
            "A value or the calls it makes may be nested too deeply."
        )
        error.location = location
        return error

    @staticmethod
    def _memory_limit_error(
        location: SourceLocation | None = None,
    ) -> ResourceLimitExceeded:
        """The limit error for memory that ran out at *location*."""
        error = ResourceLimitExceeded("Memory limit exceeded")
        error.limit = "memory"
        error.location = location
        return error

    def _locate_builtin_failure(
        self, error: GenoRuntimeError | SandboxError, location: SourceLocation | None
    ) -> None:
        """Locate a failure that left the builtin called at *location*.

        Failure-only code (proposal 0018): an error raised without a location
        gets the builtin call's, and a callback the builtin started, whose
        stack entry sits at the current depth with no call site, is
        positioned at the builtin call too. Nested builtins inside callbacks
        each locate their own depth, innermost first.
        """
        if location is None:
            return
        if error.location is None:
            if isinstance(error, GenoRuntimeError):
                error.set_location(location)
            else:
                error.location = location
        captured = error.geno_stack
        if isinstance(captured, CapturedStack):
            depth = len(self._call_stack)
            captured.locate_entry(depth, location)
            if captured.location is None and all(
                name is None for name, _site in captured.entries[depth:]
            ):
                # A lambda is not a report frame, so the innermost frame is the
                # one that called the builtin.
                captured.location = location

    def _check_requires(self, func: Closure, env: Environment, args: list[Any]) -> None:
        """Check all requires (precondition) clauses."""
        assert func.specs is not None
        for index, req in enumerate(func.specs.requires):
            try:
                condition = self.eval_expr(req.condition, env)
            except PropagateException:
                raise self._contract_violation(
                    func, "requires", "propagate", index, req, args
                ) from None
            if not condition:
                raise self._contract_violation(
                    func, "requires", "false", index, req, args
                )

    def _check_ensures(
        self, func: Closure, env: Environment, result: Any, args: list[Any]
    ) -> None:
        """Check all ensures (postcondition) clauses."""
        assert func.specs is not None
        # Create environment with 'result' bound to the return value
        # The clauses see the parameters, not the body's own variables.
        ensures_env = Environment(
            {param.name: env.bindings[param.name] for param in func.params},
            parent=func.env,
        )
        ensures_env.bind("result", result)

        for index, ens in enumerate(func.specs.ensures):
            try:
                condition = self.eval_expr(ens.condition, ensures_env)
            except PropagateException:
                raise self._contract_violation(
                    func, "ensures", "propagate", index, ens, args, env, result
                ) from None
            if not condition:
                raise self._contract_violation(
                    func, "ensures", "false", index, ens, args, env, result
                )

    def _contract_violation(
        self,
        func: Closure,
        clause: ContractClause,
        reason: ContractFailureReason,
        index: int,
        spec: RequiresClause | EnsuresClause,
        args: list[Any],
        env: Environment | None = None,
        result: Any = _NO_RESULT,
    ) -> ContractViolationError:
        """The violation for a failed clause (proposal 0018, section 6).

        Runs only once a clause has failed. The arguments shown are the
        call's (*args*, after defaults and Float widening); for ``ensures``
        a parameter the body rebound in *env* to a value that renders
        differently is reported as a checked value too.
        """
        limit = ARGUMENT_DISPLAY_LIMIT
        names = [param.name for param in func.params]
        arguments = tuple(
            (name, _builtins.format_value_bounded(value, limit))
            for name, value in zip(names, args)
        )
        checked: list[tuple[str, str]] = []
        if env is not None:
            for name, argument in arguments:
                shown = _builtins.format_value_bounded(env.lookup(name), limit)
                if shown != argument:
                    checked.append((name, shown))
        result_display = (
            None
            if result is _NO_RESULT
            else _builtins.format_value_bounded(result, limit)
        )
        function = func.display_name or func.name or "function"
        message = contract_message(
            clause=clause,
            reason=reason,
            function=function,
            clause_text=spec.source_text,
            clause_index=index,
            arguments=arguments,
            result=result_display,
            checked_values=checked,
        )
        return ContractViolationError(
            message,
            spec.condition.location,
            call_depth=len(self._call_stack),
            clause=clause,
            reason=reason,
            clause_index=index,
            result_display=result_display,
            function=function,
            clause_text=spec.source_text,
            arguments=arguments,
            checked_values=tuple(checked),
        )

    def _eval_index_access(self, expr: IndexAccess, env: Environment) -> Any:
        """Evaluate index access."""
        target = self.eval_expr(expr.target, env)
        index = self.eval_expr(expr.index, env)
        return self._index_into(target, index, expr)

    def _index_into(self, target: Any, index: Any, expr: IndexAccess) -> Any:
        if isinstance(target, list):
            if not isinstance(index, int):
                raise RuntimeError("List index must be integer", expr.location)
            position = index + len(target) if index < 0 else index
            if position < 0 or position >= len(target):
                # The index as written, as the compiled backends report it.
                raise RuntimeError(
                    f"Index {_builtins._scalar_text(index)} out of bounds for list of length {len(target)}",
                    expr.location,
                )
            return target[position]
        elif isinstance(target, ArrayValue):
            if not isinstance(index, int):
                raise RuntimeError("Array index must be integer", expr.location)
            position = index + len(target) if index < 0 else index
            if position < 0 or position >= len(target):
                raise RuntimeError(
                    f"Index {_builtins._scalar_text(index)} out of bounds for array of length {len(target)}",
                    expr.location,
                )
            return target[position]
        elif isinstance(target, str):
            if not isinstance(index, int):
                raise RuntimeError("String index must be integer", expr.location)
            position = index + len(target) if index < 0 else index
            if position < 0 or position >= len(target):
                raise RuntimeError(
                    f"Index {_builtins._scalar_text(index)} out of bounds for string of length {len(target)}",
                    expr.location,
                )
            return target[position]
        elif isinstance(target, bytes):
            if not isinstance(index, int) or isinstance(index, bool):
                raise RuntimeError("Bytes index must be integer", expr.location)
            position = index + len(target) if index < 0 else index
            if position < 0 or position >= len(target):
                raise RuntimeError(
                    f"Index {_builtins._scalar_text(index)} out of bounds for bytes of length {len(target)}",
                    expr.location,
                )
            return target[position]
        elif isinstance(target, dict):
            if index not in target:
                raise RuntimeError(
                    f"Key not found: {_builtins.stringify_value(index)}", expr.location
                )
            return target[index]
        elif isinstance(target, tuple) and isinstance(index, int):
            # The checker allows only a literal index within the tuple's arity.
            return target[index]
        else:
            raise RuntimeError(
                f"Cannot index into {type(target).__name__}", expr.location
            )

    def _eval_field_access(self, expr: FieldAccess, env: Environment) -> Any:
        """Evaluate field access."""
        target = expr.target
        if type(target) is TypeIdentifier:
            # Before a `.`, a module's name is that module, even when a
            # nullary constructor shares it.
            namespace = env.lookup(target.name)
            if isinstance(namespace, _ModuleNamespace):
                return self._field_of(namespace, expr)
        return self._field_of(self.eval_expr(target, env), expr)

    def _field_of(self, target: Any, expr: FieldAccess) -> Any:
        if isinstance(target, _ModuleNamespace):
            ns = target.members
            if expr.field_name in ns:
                return ns[expr.field_name]
            raise RuntimeError(
                f"Module '{target.name}' has no symbol '{expr.field_name}'",
                expr.location,
            )

        if isinstance(target, ConstructorValue):
            if expr.field_name in target.fields:
                return target.fields[expr.field_name]
            raise RuntimeError(
                f"No field '{expr.field_name}' on {target.constructor}", expr.location
            )

        raise RuntimeError(
            f"Cannot access field on {type(target).__name__}", expr.location
        )

    def _eval_propagate(self, expr: PropagateExpr, env: Environment) -> Any:
        """Evaluate the ? propagation operator."""
        value = self.eval_expr(expr.operand, env)
        if not isinstance(value, ConstructorValue):
            raise RuntimeError(
                f"'?' requires Option or Result value, got {type(value).__name__}",
                expr.location,
            )
        if value.constructor == "Some":
            return value.fields["value"]
        elif value.constructor == "None":
            raise PropagateException(ConstructorValue("None", {}))
        elif value.constructor == "Ok":
            return value.fields["value"]
        elif value.constructor == "Err":
            raise PropagateException(
                _promote_to_float_shape(value, expr._propagated_promotion)
            )
        else:
            raise RuntimeError(
                f"'?' requires Option or Result value, got {value.constructor}(...)",
                expr.location,
            )

    def _eval_with_expr(self, expr: WithExpr, env: Environment) -> Any:
        """Evaluate a with expression: create a copy with updated fields."""
        target = self.eval_expr(expr.target, env)

        if not isinstance(target, ConstructorValue):
            raise RuntimeError(
                f"'with' requires a constructor value, got {type(target).__name__}",
                expr.location,
            )

        new_fields = dict(target.fields)
        for field_name, value_expr in expr.updates:
            new_fields[field_name] = self._eval_stored(value_expr, env)

        return ConstructorValue(target.constructor, new_fields, target.scope)

    def _eval_list_comprehension(
        self, expr: ListComprehension, env: Environment
    ) -> Any:
        """Evaluate a list comprehension."""
        iterable = self._eval_stored(expr.iterable, env)
        if not isinstance(iterable, list):
            raise RuntimeError(
                f"List comprehension requires a list, got {type(iterable).__name__}",
                expr.iterable.location,
            )
        result: list[Any] = []
        for item in iterable:
            comp_env = env.child()
            comp_env.bind(expr.variable, item)
            if expr.condition is not None:
                cond = self.eval_expr(expr.condition, comp_env)
                if not cond:
                    continue
            if len(result) >= self.sandbox_config.max_collection_size:
                self._check_collection_size("List", len(result) + 1, expr.location)
            item = self.eval_expr(expr.element_expr, comp_env)
            result.append(_promote_stored(item, expr.element_expr))
        return result

    def _eval_await(self, expr: AwaitExpr, env: Environment) -> Any:
        """Evaluate an await expression — execute the async value synchronously.

        The awaited body runs here, so its frame's call site is the awaited
        call when ``await`` wraps the call directly (``await f(x)``), and the
        ``await`` itself otherwise (proposal 0018, section 2).
        """
        value = self.eval_expr(expr.expr, env)
        awaited = expr.expr
        site = awaited.location if isinstance(awaited, FunctionCall) else expr.location
        return self._execute_async_value(value, site)

    def _execute_async_value(self, value: Any, location: SourceLocation | None) -> Any:
        """Execute a deferred async closure, or return a synchronous value.

        An ``Async`` value runs once: awaiting it again gives the first
        result, or raises the first error again (#136).
        """
        if isinstance(value, AsyncValue):
            if value.done:
                if value.error is not None:
                    raise value.error
                return value.result
            if value.running:
                raise RuntimeError("An Async value cannot await itself", location)
            value.running = True
            finished = False
            try:
                value.result = self._run_async_value(value, location)
                finished = True
            finally:
                if not finished:
                    value.error = sys.exc_info()[1]
                value.done = True
            return value.result
        # If not an AsyncValue, return as-is (identity await)
        return value

    def _run_async_value(
        self, value: AsyncValue, location: SourceLocation | None
    ) -> Any:
        """Run an async closure's body, as a frame started at *location*.

        The body bypasses ``_call_function`` (its call only created the
        ``Async``), so this pushes, captures and pops the stack entry the same
        way (proposal 0018).
        """
        func = value.closure
        if isinstance(func, PromotedFunction):
            result = self._execute_async_value(value.args[0], location)
            return _promote_to_float_shape(result, func.result, func.enclosing)
        if self.call_depth >= self.max_recursion_depth:
            # See _call_function for why this is a RecursionLimitError.
            raise self._recursion_limit_error(location)
        self.call_depth += 1
        self._call_stack.append((func.display_name or func.name, location))
        try:
            call_env = func.env.child()
            for param, arg in zip(func.params, value.args):
                call_env.bind(param.name, arg)
            if func.specs:
                self._check_requires(func, call_env, value.args)
            try:
                block_env = call_env
                for stmt in func.body:
                    self.exec_stmt(stmt, block_env)
                    while block_env.rest is not None:
                        block_env = block_env.rest
                result = ()
            except ReturnException as ret:
                result = ret.value
            except PropagateException as prop:
                result = prop.value
            except BreakException:
                raise RuntimeError("'break' outside of loop", location)
            except ContinueException:
                raise RuntimeError("'continue' outside of loop", location)
            if func.specs:
                self._check_ensures(func, call_env, result, value.args)
            self._check_value_size(result, location)
            return result
        except (RuntimeError, SandboxError) as e:
            if e.geno_stack is None:
                e.geno_stack = CapturedStack(list(self._call_stack), e.location)
            raise
        finally:
            self._call_stack.pop()
            self.call_depth -= 1

    def _eval_pipeline(self, expr: Pipeline, env: Environment) -> Any:
        """Evaluate a pipeline expression."""
        current = self.eval_expr(expr.initial, env)
        current_type = expr.initial._resolved_type

        for stage in expr.stages:
            if stage._call is not None:
                stage_env = env.child()
                stage_env.bind(_PIPED_VALUE, current)
                current = self._eval_function_call(stage._call, stage_env)
                current_type = stage._call._resolved_type
                continue
            func = self.eval_expr(stage.function, env)

            # Without a placeholder the piped value is the first argument,
            # so snapshot it before evaluating any later argument's effects.
            has_placeholder = any(
                isinstance(arg, PlaceholderExpr) for arg in stage.arguments
            )
            promotions = stage._piped_promotions
            args = (
                []
                if has_placeholder
                else [
                    self._passed_value(
                        _promote_to_float_shape(current, promotions.get(0)),
                        current_type,
                    )
                ]
            )
            for arg_expr in stage.arguments:
                if isinstance(arg_expr, PlaceholderExpr):
                    piped = _promote_to_float_shape(current, promotions.get(len(args)))
                    args.append(self._passed_value(piped, current_type))
                else:
                    args.append(self._eval_argument(arg_expr, env))

            current = self._call_function(func, args, stage.location, trusted=True)
            stage_type = stage.function._resolved_type
            current_type = (
                stage_type.return_type if isinstance(stage_type, FuncType) else None
            )

        return current

    def _eval_placeholder(self, expr: PlaceholderExpr, env: Environment) -> Any:
        """The value piped into the stage whose call *expr* stands in."""
        return env.lookup(_PIPED_VALUE)

    def _eval_lambda(self, expr: LambdaExpr, env: Environment) -> Closure:
        """Evaluate a lambda expression."""
        if expr.block_body is not None:
            body = expr.block_body
        else:
            assert expr.body is not None
            return_stmt = ReturnStatement(location=expr.location, value=expr.body)
            expected = getattr(expr.body, "_expected_runtime_type", None)
            if expected is not None:
                return_stmt._expected_runtime_type = expected
            body = [return_stmt]
        scope: Environment | None = env
        while scope is not None and not scope.captured:
            scope.captured = True
            scope = scope.parent
        return Closure(
            params=expr.params,
            body=body,
            env=env,
        )

    def _eval_field_default(self, scope: str, constructor: str, field_name: str) -> Any:
        """Evaluate a type variant field's default expression in its defining scope."""
        default_expr, field_type, defining_env = self._field_default_entries[
            (scope, constructor, field_name)
        ]
        value = self.eval_expr(default_expr, defining_env)
        value = _promote_int_to_expected_float(
            value,
            getattr(default_expr, "_expected_runtime_type", field_type),
            default_expr,
        )
        return self._bound_value(value)

    def _eval_constructor_call(
        self, expr: ConstructorCall, env: Environment
    ) -> ConstructorValue:
        """Evaluate a constructor call.

        Built-in type variants (Option, Result, JsonValue, HttpResponse,
        HttpRequest, ProcessResult, FileKind, FileMetadata) are registered in
        `type_defs` at init
        time so they are resolved dynamically through the same path as
        user-defined types.
        """
        ctor_name = expr._resolved_constructor or expr.constructor
        type_def: TypeDef | None = (
            self._scoped_type_defs.get(expr._constructor_scope)
            if expr._constructor_scope
            else None
        )
        if type_def is None:
            parent_type = self._constructor_to_type.get(ctor_name)
            if parent_type is not None:
                type_def = self.type_defs.get(parent_type)
        if type_def is not None:
            for variant in type_def.variants:
                if variant.name == ctor_name:
                    field_names = [field_name for field_name, _ in variant.fields]
                    default_fields = set(variant.field_defaults.keys())
                    if expr.argument_names is None and not default_fields:
                        if len(expr.arguments) != len(variant.fields):
                            raise RuntimeError(
                                f"Constructor {expr.constructor} expects "
                                f"{len(variant.fields)} arguments, "
                                f"got {len(expr.arguments)}",
                                expr.location,
                            )
                        order = list(range(len(field_names)))
                    else:
                        try:
                            order = constructor_argument_order(
                                expr.constructor,
                                expr.argument_names
                                if expr.argument_names is not None
                                else [None] * len(expr.arguments),
                                field_names,
                                default_fields=default_fields,
                            )
                        except ValueError as exc:
                            raise RuntimeError(str(exc), expr.location) from None
                    # Evaluate supplied arguments in source order, then place by field.
                    values = [self._eval_stored(arg, env) for arg in expr.arguments]
                    scope = (
                        expr._constructor_scope
                        or type_def._json_constructor_scope
                        or f".{type_def.name}"
                    )
                    fields: dict[str, Any] = {}
                    for field_name, index in zip(field_names, order):
                        if index == -1:
                            fields[field_name] = self._eval_field_default(
                                scope, ctor_name, field_name
                            )
                        else:
                            fields[field_name] = values[index]

                    return ConstructorValue(ctor_name, fields, expr._constructor_scope)

        raise RuntimeError(f"Unknown constructor: {expr.constructor}", expr.location)

    def _eval_tuple(self, expr: TupleExpr, env: Environment) -> tuple:
        """Evaluate a tuple expression."""
        if not expr.elements:
            return ()  # Unit
        self._check_collection_size("Tuple", len(expr.elements), expr.location)
        result = tuple(self.eval_expr(e, env) for e in expr.elements)
        return tuple(map(_promote_stored, result, expr.elements))

    def _eval_match_expr(self, expr: MatchExpr, env: Environment) -> Any:
        """Evaluate a match expression."""
        scrutinee = self.eval_expr(expr.scrutinee, env)

        for arm in expr.arms:
            bindings = self._match_pattern(arm.pattern, scrutinee)
            if bindings is not None:
                arm_env = env.child()
                for name, value in bindings.items():
                    arm_env.bind(name, value)

                # Check guard condition if present
                if arm.guard is not None:
                    guard_result = self.eval_expr(arm.guard, arm_env)
                    if not guard_result:
                        continue

                # Execute arm body
                try:
                    for stmt in arm.body:
                        self.exec_stmt(stmt, arm_env)
                    return None
                except ReturnException as ret:
                    return _promote_int_to_expected_float(
                        ret.value, getattr(expr, "_resolved_type", None)
                    )

        raise RuntimeError(
            f"No matching pattern in match expression for value {self._format_value(scrutinee)}",
            expr.location,
        )

    # =========================================================================
    # Pattern Matching
    # =========================================================================

    def _match_pattern(self, pattern: Pattern, value: Any) -> dict[str, Any] | None:
        """
        Try to match a pattern against a value.

        Each recursive call counts as a step so that deeply nested pattern
        matching respects the step budget and cooperative timeout.

        Returns:
            Dictionary of bindings if match succeeds, None otherwise
        """
        self._step()
        if isinstance(pattern, WildcardPattern):
            return {}

        if isinstance(pattern, VariablePattern):
            return {pattern.name: value}

        if isinstance(pattern, LiteralPattern):
            if type(pattern.value) is int:
                self._check_integer_bits(pattern.value, pattern.location)
            if self._values_equal(pattern.value, value):
                return {}
            return None

        if isinstance(pattern, ConstructorPattern):
            if not isinstance(value, ConstructorValue):
                return None
            expected_ctor = pattern._resolved_constructor or pattern.constructor
            if value.constructor != expected_ctor:
                return None
            if pattern.field_names is not None:
                # Only a program that skipped type checking still names its
                # fields here; match them by name.
                if any(name not in value.fields for name in pattern.field_names):
                    return None
                field_values = [value.fields[name] for name in pattern.field_names]
            elif len(pattern.subpatterns) != len(value.fields):
                return None
            else:
                field_values = list(value.fields.values())

            bindings = {}
            for subpat, field_val in zip(pattern.subpatterns, field_values):
                sub_bindings = self._match_pattern(subpat, field_val)
                if sub_bindings is None:
                    return None
                bindings.update(sub_bindings)

            return bindings

        if isinstance(pattern, TuplePattern):
            if not pattern.elements:
                return {} if value is None or value == () else None
            # Tuples are fixed-arity, so a matching pattern must have the same
            # length; the typechecker already rejects mismatched arities, and
            # this keeps the interpreter safe for untyped/dynamic values.
            if not isinstance(value, tuple) or len(value) != len(pattern.elements):
                return None

            tuple_bindings: dict[str, Any] = {}
            for elem_pat, elem_val in zip(pattern.elements, value):
                sub_bindings = self._match_pattern(elem_pat, elem_val)
                if sub_bindings is None:
                    return None
                tuple_bindings.update(sub_bindings)
            return tuple_bindings

        if isinstance(pattern, ListPattern):
            if not isinstance(value, list):
                return None

            # Check if pattern contains a rest element
            rest_index = None
            for i, elem_pat in enumerate(pattern.elements):
                if isinstance(elem_pat, RestPattern):
                    rest_index = i
                    break

            if rest_index is not None:
                # Pattern has a rest element
                fixed_before = rest_index
                fixed_after = len(pattern.elements) - rest_index - 1
                min_required = fixed_before + fixed_after
                if len(value) < min_required:
                    return None

                bindings = {}
                # Match elements before rest
                for i in range(fixed_before):
                    sub_bindings = self._match_pattern(pattern.elements[i], value[i])
                    if sub_bindings is None:
                        return None
                    bindings.update(sub_bindings)

                # Bind rest
                rest_pat = pattern.elements[rest_index]
                rest_values = value[
                    fixed_before : len(value) - fixed_after
                    if fixed_after > 0
                    else len(value)
                ]
                if isinstance(rest_pat, RestPattern) and rest_pat.name is not None:
                    bindings[rest_pat.name] = rest_values

                # Match elements after rest
                for i in range(fixed_after):
                    pat_idx = rest_index + 1 + i
                    val_idx = len(value) - fixed_after + i
                    sub_bindings = self._match_pattern(
                        pattern.elements[pat_idx], value[val_idx]
                    )
                    if sub_bindings is None:
                        return None
                    bindings.update(sub_bindings)
            else:
                # No rest element - exact length match required
                if len(pattern.elements) != len(value):
                    return None

                bindings = {}
                for elem_pat, elem_val in zip(pattern.elements, value):
                    sub_bindings = self._match_pattern(elem_pat, elem_val)
                    if sub_bindings is None:
                        return None
                    bindings.update(sub_bindings)

            return bindings

        return None

    # =========================================================================
    # Statement Execution
    # =========================================================================

    def exec_stmt(self, stmt: Statement, env: Environment) -> None:
        """Execute a statement."""
        # Inlined _step fast path; see eval_expr.
        steps = self.steps + 1
        self.steps = steps
        if steps > self._step_limit or not (steps & self._TIMEOUT_POLL_MASK):
            self._step_checks(getattr(stmt, "location", None))

        # Exact-type dispatch; see eval_expr for rationale.
        handler = _STMT_DISPATCH.get(stmt.__class__)
        if handler is None:
            handler = _dispatch_via_mro(_STMT_DISPATCH, stmt)
            if handler is None:
                raise RuntimeError(
                    f"Unknown statement type: {type(stmt).__name__}", stmt.location
                )
        handler(self, stmt, env)

    def _exec_break(self, stmt: BreakStatement, env: Environment) -> None:
        raise BreakException()

    def _exec_continue(self, stmt: ContinueStatement, env: Environment) -> None:
        raise ContinueException()

    def _exec_expression_stmt(
        self, stmt: ExpressionStatement, env: Environment
    ) -> None:
        self.eval_expr(stmt.expression, env)

    def _exec_extern(self, stmt: "_ExternCall", env: Environment) -> None:
        """The body of an extern function (proposal 0025): call the host.

        Only the Python binding runs here; the capability is checked first,
        so a program that is not granted ``ffi`` never imports host code.
        """
        from . import _runtime_support as _runtime
        from .typed_json import InterpreterJsonOps

        defn = stmt.defn
        if not self._ffi_granted:
            error: Any = RuntimeError(
                capability_denied_message(defn.name, "ffi"),
                stmt.location,
                error_code=ErrorCode.RUNTIME_CAPABILITY_DENIED,
            )
            error._geno_capability_denied = "ffi"
            raise error
        shapes = defn._extern_shapes
        if shapes is None:
            raise RuntimeError(
                f"Extern function '{defn.name}' was not type-checked",
                stmt.location,
            )
        bindings = defn.extern_bindings or {}
        spec = bindings.get("python")
        binding = None if spec is None else python_binding(spec)
        arguments = [env.lookup(param.name) for param in defn.params]

        def _extern_size(kind: str, size: int) -> None:
            try:
                self._check_collection_size(kind, size, stmt.location)
            except RuntimeLimitError as exc:
                raise _runtime._GenoExternLimit(exc) from None

        def _extern_int(value: int) -> None:
            try:
                self._check_integer_bits(value, stmt.location)
            except RuntimeLimitError as exc:
                raise _runtime._GenoExternLimit(exc) from None

        ops = InterpreterJsonOps(
            {key: value.func for key, value in self._builtin_functions.items()},
            extern_size=_extern_size,
            extern_int=_extern_int,
        )
        try:
            if defn.is_async:
                call = _runtime._geno_extern_invoke_async(
                    defn.name,
                    binding,
                    arguments,
                    shapes.params,
                    shapes.result,
                    ops,
                    shapes.types,
                )
                with self._extern_event_loop() as event_loop:
                    value = event_loop.run(call)
            else:
                value = _runtime._geno_extern_invoke(
                    defn.name,
                    binding,
                    arguments,
                    shapes.params,
                    shapes.result,
                    ops,
                    shapes.types,
                )
        except _runtime._GenoExternFailure as failure:
            raise RuntimeError(
                str(failure), stmt.location, error_code=ErrorCode.RUNTIME_PANIC
            ) from None
        self._check_collection_limits([value], stmt.location)
        raise ReturnException(value)

    def _exec_assert(self, stmt: AssertStatement, env: Environment) -> None:
        comparison, negated = stmt.comparison()
        operands: list[Any] = []
        if comparison is None:
            if self.eval_expr(stmt.expression, env):
                return
        else:
            check = copy(comparison)
            for side in ("left", "right"):
                operand = getattr(comparison, side)
                operands.append(self.eval_expr(operand, env))
                setattr(check, side, _EvaluatedExpr(operand.location, operands[-1]))
            if bool(self.eval_expr(check, env)) != negated:
                return
        shown = [
            _builtins.format_value_bounded(operand, ASSERT_OPERAND_LIMIT)
            for operand in operands
        ]
        raise RuntimeError(assertion_message(stmt.source_text, shown), stmt.location)

    def _bound_value(self, value: Any, owns: bool = False) -> Any:
        """The value a binding or a slot takes, when it must not share *value*."""
        if not self._shares_values:
            return copy_value(value)
        return _unshared_part(value) if owns else value

    def _exec_let(self, stmt: LetStatement, env: Environment) -> None:
        """Execute a let statement."""
        value = self.eval_expr(stmt.value, env)
        value = _promote_int_to_expected_float(
            value,
            getattr(stmt, "_expected_runtime_type", stmt.type_annotation),
            stmt.value,
        )
        value = self._bound_value(value, stmt._owns_value)
        env.declare(stmt.name, value, mutable=False)

    def _bind_module_constants(self, program: Program, env: Environment) -> None:
        """Bind every module-level constant of *program* into *env*."""
        for defn in program.definitions:
            if not isinstance(defn, ModuleConstant):
                continue
            value = self.eval_expr(defn.value, env)
            value = _promote_int_to_expected_float(
                value,
                getattr(defn, "_expected_runtime_type", defn.type_annotation),
                defn.value,
            )
            env.bind(defn.name, self._bound_value(value), mutable=False)

    def _exec_var(self, stmt: VarStatement, env: Environment) -> None:
        """Execute a var statement."""
        value = self.eval_expr(stmt.value, env)
        value = _promote_int_to_expected_float(
            value,
            getattr(stmt, "_expected_runtime_type", stmt.type_annotation),
            stmt.value,
        )
        value = self._bound_value(value, stmt._owns_value)
        env.declare(stmt.name, value, mutable=True)

    def _exec_tuple_destructure(
        self, stmt: TupleDestructureStatement, env: Environment
    ) -> None:
        """Execute a tuple destructuring statement."""
        value = _promote_int_to_expected_float(
            self.eval_expr(stmt.value, env),
            getattr(stmt.value, "_expected_runtime_type", None),
            stmt.value,
        )
        if not isinstance(value, tuple) or len(value) != len(stmt.names):
            raise RuntimeError(
                f"Expected {len(stmt.names)}-element tuple, got {type(value).__name__}",
                stmt.location,
            )
        for name, elem in zip(stmt.names, value):
            owned = self._bound_value(elem, name in stmt._owning_names)
            env = env.declare(name, owned, mutable=stmt.mutable)

    def _exec_pattern_destructure(
        self, stmt: PatternDestructureStatement, env: Environment
    ) -> None:
        """Execute an irrefutable record destructuring statement."""
        value = _promote_int_to_expected_float(
            self.eval_expr(stmt.value, env),
            getattr(stmt.value, "_expected_runtime_type", None),
            stmt.value,
        )
        bindings = self._match_pattern(stmt.pattern, value)
        if bindings is None:
            raise RuntimeError(
                f"Record destructuring failed to match {stmt.pattern.constructor}",
                stmt.location,
            )
        for name, bound_val in bindings.items():
            owned = self._bound_value(bound_val, name in stmt._owning_names)
            env = env.declare(name, owned, mutable=stmt.mutable)

    def _exec_assign(self, stmt: AssignStatement, env: Environment) -> None:
        """Execute an assignment."""
        value = self.eval_expr(stmt.value, env)
        value = _promote_int_to_expected_float(
            value, getattr(stmt, "_expected_runtime_type", None), stmt.value
        )
        value = self._bound_value(value, stmt._owns_value)
        if not env.assign(stmt.target, value):
            raise RuntimeError(
                f"Cannot assign to '{stmt.target}': not mutable or not defined",
                stmt.location,
            )

    def _exec_index_assign(self, stmt: IndexAssignStatement, env: Environment) -> None:
        """Execute an index assignment: arr[i] = value."""
        target = self.eval_expr(stmt.target, env)
        index = self._eval_stored(stmt.index, env)
        value = self._bound_value(self._eval_stored(stmt.value, env))
        self._check_value_size(index, stmt.location)
        self._check_value_size(value, stmt.location)

        if isinstance(target, ArrayValue):
            if not isinstance(index, int):
                raise RuntimeError("Array index must be integer", stmt.location)
            if index < 0 or index >= len(target):
                raise RuntimeError(
                    f"Index {_builtins._scalar_text(index)} out of bounds for array of length {len(target)}",
                    stmt.location,
                )
            target[index] = value
        elif isinstance(target, VecValue):
            if not isinstance(index, int):
                raise RuntimeError("Vec index must be integer", stmt.location)
            if index < 0 or index >= len(target._elements):
                raise RuntimeError(
                    f"Index {_builtins._scalar_text(index)} out of bounds for vec of length {len(target._elements)}",
                    stmt.location,
                )
            target._elements[index] = value
        elif isinstance(target, MutableMapValue):
            try:
                is_new_key = index not in target._data
            except TypeError:
                raise RuntimeError(
                    f"MutableMap key must be hashable, got {type(index).__name__}",
                    stmt.location,
                ) from None
            if is_new_key:
                self._check_collection_size(
                    "MutableMap", len(target._data) + 1, stmt.location
                )
            target._data[copy_value(index)] = value
        else:
            raise RuntimeError(
                f"Cannot use index assignment on {type(target).__name__}",
                stmt.location,
            )

    def _hold_path_indices(
        self, expr: Expression, env: Environment, indices: dict[int, Any]
    ) -> Any:
        """Read a field write's path, keeping its indices by expression ID.

        A write whose value could keep a part on the path evaluates the value
        before those parts are replaced by copies, but after the indices.
        """
        if isinstance(expr, FieldAccess):
            parent = self._hold_path_indices(expr.target, env, indices)
            return self._field_of(parent, expr)
        if isinstance(expr, IndexAccess):
            parent = self._hold_path_indices(expr.target, env, indices)
            index = indices[id(expr)] = self.eval_expr(expr.index, env)
            return self._index_into(parent, index, expr)
        return self.eval_expr(expr, env)

    def _eval_write_target(
        self, expr: Expression, env: Environment, indices: dict[int, Any]
    ) -> Any:
        """Evaluate the value a field write lands in, unsharing its path.

        A snapshot keeps one copy of a part that two places shared, so each
        constructor, list or map reached on the way to the write is copied
        and put back first.  The write then never shows through another path
        to the same part (#129).  The root binding is already its own copy.
        A tuple cannot be written in place, so a write through one of its
        elements copies that element alone and puts back a tuple rebuilt
        around the copy; a tuple root is rebound to the rebuilt tuple.
        """
        return self._own_write_path(expr, env, indices)[0]

    def _own_write_path(
        self, expr: Expression, env: Environment, indices: dict[int, Any]
    ) -> tuple[Any, Callable[[Any], object] | None]:
        """``_eval_write_target``, with how to put back a rebuilt tuple there."""
        if isinstance(expr, Identifier):
            return self.eval_expr(expr, env), partial(env.assign, expr.name)
        if isinstance(expr, FieldAccess):
            parent, _ = self._own_write_path(expr.target, env, indices)
            if (
                isinstance(parent, ConstructorValue)
                and expr.field_name in parent.fields
            ):
                put = partial(_put_field, parent, expr.field_name)
                child = _unshared_part(parent.fields[expr.field_name])
                put(child)
                return child, put
            return self._field_of(parent, expr), None
        if isinstance(expr, IndexAccess):
            parent, put_parent = self._own_write_path(expr.target, env, indices)
            index = (
                indices[id(expr)]
                if id(expr) in indices
                else self.eval_expr(expr.index, env)
            )
            child = self._index_into(parent, index, expr)
            if isinstance(parent, tuple):
                if put_parent is None:
                    return child, None
                position = index + len(parent) if index < 0 else index
                put = partial(_put_tuple_element, parent, position, put_parent)
                owned = _unshared_part(child)
                if owned is not child:
                    put(owned)
                return owned, put
            if isinstance(parent, (list, ArrayValue)):
                position = index + len(parent) if index < 0 else index
                child = _unshared_part(child)
                parent[position] = child
                return child, partial(parent.__setitem__, position)
            if isinstance(parent, dict):
                child = _unshared_part(child)
                parent[index] = child
                return child, partial(parent.__setitem__, index)
            return child, None
        return self.eval_expr(expr, env), None

    def _exec_field_assign(self, stmt: FieldAssignStatement, env: Environment) -> None:
        """Execute a field assignment: obj.field = value."""
        indices: dict[int, Any] = {}
        if stmt._value_first:
            self._hold_path_indices(stmt.target, env, indices)
            value = self._bound_value(self._eval_stored(stmt.value, env))
            target = self._eval_write_target(stmt.target, env, indices)
        else:
            target = self._eval_write_target(stmt.target, env, indices)
            value = self._bound_value(self._eval_stored(stmt.value, env))
        self._check_value_size(value, stmt.location)

        if isinstance(target, ConstructorValue):
            if stmt.field_name in target.fields:
                # Mutate by creating a new fields dict and replacing _fields
                new_fields = dict(target.fields)
                new_fields[stmt.field_name] = value
                object.__setattr__(target, "_fields", MappingProxyType(new_fields))
                # The new field has not been walked with the rest of the value.
                object.__setattr__(target, "_limits_checked", None)
            else:
                raise RuntimeError(
                    f"No field '{stmt.field_name}' on {target.constructor}",
                    stmt.location,
                )
        else:
            raise RuntimeError(
                f"Cannot assign field on {type(target).__name__}", stmt.location
            )

    def _exec_if(self, stmt: IfStatement, env: Environment) -> None:
        """Execute an if statement."""
        while not self.eval_expr(stmt.condition, env):
            body = stmt.else_body
            if len(body) != 1 or not isinstance(body[0], IfStatement):
                break
            # An `else if`, in this loop: a long chain needs no call depth.
            stmt = body[0]
            self._step(stmt.location)
        else:
            body = stmt.then_body
        block_env = env.child()
        for s in body:
            self.exec_stmt(s, block_env)
            while block_env.rest is not None:
                block_env = block_env.rest

    def _exec_while(self, stmt: WhileStatement, env: Environment) -> None:
        """Execute a while loop."""
        while self.eval_expr(stmt.condition, env):
            body_env = env.child()
            try:
                for s in stmt.body:
                    self.exec_stmt(s, body_env)
                    while body_env.rest is not None:
                        body_env = body_env.rest
            except BreakException:
                break
            except ContinueException:
                continue

    def _exec_for(self, stmt: ForStatement, env: Environment) -> None:
        """Execute a for loop."""
        iterable = _promote_int_to_expected_float(
            self.eval_expr(stmt.iterable, env),
            getattr(stmt.iterable, "_expected_runtime_type", None),
            stmt.iterable,
        )
        if not isinstance(iterable, (list, ArrayValue)):
            raise RuntimeError(
                f"Cannot iterate over {type(iterable).__name__}", stmt.location
            )

        # Snapshot array elements so mutations during iteration are safe
        items = (
            list(iterable._elements) if isinstance(iterable, ArrayValue) else iterable
        )
        for item in items:
            body_env = env.child()
            body_env.bind(stmt.variable, item)
            try:
                for s in stmt.body:
                    self.exec_stmt(s, body_env)
                    while body_env.rest is not None:
                        body_env = body_env.rest
            except BreakException:
                break
            except ContinueException:
                continue

    def _exec_match(self, stmt: MatchStatement, env: Environment) -> None:
        """Execute a match statement."""
        scrutinee = self.eval_expr(stmt.scrutinee, env)

        for arm in stmt.arms:
            bindings = self._match_pattern(arm.pattern, scrutinee)
            if bindings is not None:
                arm_env = env.child()
                for name, value in bindings.items():
                    arm_env.bind(name, value)

                # Check guard condition if present
                if arm.guard is not None:
                    guard_result = self.eval_expr(arm.guard, arm_env)
                    if not guard_result:
                        continue

                for s in arm.body:
                    self.exec_stmt(s, arm_env)
                    while arm_env.rest is not None:
                        arm_env = arm_env.rest
                return

        raise RuntimeError(
            f"No matching pattern in match statement for value {self._format_value(scrutinee)}",
            stmt.location,
        )

    def _exec_return(self, stmt: ReturnStatement, env: Environment) -> None:
        """Execute a return statement."""
        value = self.eval_expr(stmt.value, env)
        value = _promote_int_to_expected_float(
            value, getattr(stmt, "_expected_runtime_type", None), stmt.value
        )
        raise ReturnException(value)


# =============================================================================
# Binary Operator Functions
# =============================================================================

# One function per operator, built once at import. The previous
# implementation rebuilt an 18-lambda dict on every binary operation.
# Operator-specific allocation/bomb pre-checks live with their operator so
# the common path pays only a dict lookup and a call; the caller
# (_eval_binary_op) applies the shared result guards (complex rejection,
# integer bit-length) to every operator's result.


def _binop_add(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    # Pre-check collection size before allocation to prevent OOM
    if isinstance(a, (str, bytes, list)) and isinstance(b, type(a)):
        expected = len(a) + len(b)
        limit = interp.sandbox_config.max_collection_size
        if expected > limit:
            kind = (
                "String"
                if isinstance(a, str)
                else ("Bytes" if isinstance(a, bytes) else "List")
            )
            raise RuntimeLimitError(
                f"{kind} size exceeds limit ({expected} > {limit})",
                expr.location,
                limit="collection size",
            )
    return a + b


def _binop_sub(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a - b


def _binop_mul(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    # Pre-check collection size before allocation to prevent OOM
    if isinstance(a, (str, list)) and isinstance(b, int):
        expected = len(a) * max(b, 0)
        limit = interp.sandbox_config.max_collection_size
        if expected > limit:
            kind = "String" if isinstance(a, str) else "List"
            raise RuntimeLimitError(
                f"{kind} size exceeds limit ({expected} > {limit})",
                expr.location,
                limit="collection size",
            )
    elif isinstance(b, (str, list)) and isinstance(a, int):
        expected = len(b) * max(a, 0)
        limit = interp.sandbox_config.max_collection_size
        if expected > limit:
            kind = "String" if isinstance(b, str) else "List"
            raise RuntimeLimitError(
                f"{kind} size exceeds limit ({expected} > {limit})",
                expr.location,
                limit="collection size",
            )
    return a * b


def _binop_div(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    if isinstance(a, int) and isinstance(b, int):
        return _int_trunc_divmod(a, b)[0]
    return a / b


def _binop_mod(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return _numeric_mod(a, b)


def _binop_eq(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> bool:
    return interp._values_equal(a, b)


def _binop_ne(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> bool:
    return not interp._values_equal(a, b)


def _binop_lt(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a < b


def _binop_gt(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a > b


def _binop_le(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a <= b


def _binop_ge(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a >= b


def _binop_pow(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    # Guard against exponentiation bombs
    if isinstance(b, int):
        if b < 0:
            pass  # Negative exponent produces float, not a bomb
        elif isinstance(a, int) and a not in (-1, 0, 1) and b > 0:
            # The least the result can take, and at least half of what it does;
            # the caller checks the exact size.
            est_bits = (a.bit_length() - 1) * b + 1
            if est_bits > interp.sandbox_config.max_integer_bits:
                raise RuntimeLimitError(
                    "Exponentiation result too large (estimated "
                    f"{_builtins._scalar_text(est_bits)} bits)",
                    expr.location,
                    limit="integer size",
                )
    return a**b


def _binop_bitand(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a & b


def _binop_bitxor(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    return a ^ b


def _check_shift_amount(
    interp: "Interpreter", expr: BinaryOp, b: Any, direction: str
) -> None:
    # Guard against shift bombs
    if isinstance(b, int):
        if b < 0:
            raise RuntimeError("Negative shift count", expr.location)
        if b > interp.sandbox_config.max_integer_bits:
            raise RuntimeLimitError(
                f"{direction} shift amount too large ({_builtins._scalar_text(b)} bits)",
                expr.location,
                limit="integer size",
            )


def _binop_lshift(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    _check_shift_amount(interp, expr, b, "Left")
    return a << b


def _binop_rshift(interp: "Interpreter", expr: BinaryOp, a: Any, b: Any) -> Any:
    _check_shift_amount(interp, expr, b, "Right")
    return a >> b


# "and"/"or" are handled by short-circuit branches in _eval_binary_op and
# never reach this table.
_BINOP_FUNCS: dict[str, Any] = {
    "+": _binop_add,
    "-": _binop_sub,
    "*": _binop_mul,
    "/": _binop_div,
    "%": _binop_mod,
    "==": _binop_eq,
    "!=": _binop_ne,
    "<": _binop_lt,
    ">": _binop_gt,
    "<=": _binop_le,
    ">=": _binop_ge,
    "**": _binop_pow,
    "&": _binop_bitand,
    "^": _binop_bitxor,
    "<<": _binop_lshift,
    ">>": _binop_rshift,
}


@dataclass
class _EvaluatedExpr(Expression):
    """An expression that was evaluated already."""

    value: Any

    def accept(self, visitor: Any) -> Any:  # pragma: no cover - never visited
        raise NotImplementedError


# =============================================================================
# Dispatch Tables
# =============================================================================

# Exact node type -> unbound handler. Built once at import; eval_expr and
# exec_stmt look up type(node) directly instead of walking isinstance chains
# (AST nodes inherit from an ABC, making isinstance disproportionately slow).
_EXPR_DISPATCH: dict[type, Any] = {
    IntegerLiteral: Interpreter._eval_integer_literal,
    FloatLiteral: Interpreter._eval_float_literal,
    StringLiteral: Interpreter._eval_string_literal,
    FStringExpr: Interpreter._eval_fstring,
    BooleanLiteral: Interpreter._eval_boolean_literal,
    Identifier: Interpreter._eval_identifier,
    TypeIdentifier: Interpreter._eval_type_identifier,
    ListLiteral: Interpreter._eval_list_literal,
    MapLiteral: Interpreter._eval_map_literal,
    BinaryOp: Interpreter._eval_binary_op,
    UnaryOp: Interpreter._eval_unary_op,
    FunctionCall: Interpreter._eval_function_call,
    IndexAccess: Interpreter._eval_index_access,
    FieldAccess: Interpreter._eval_field_access,
    Pipeline: Interpreter._eval_pipeline,
    PlaceholderExpr: Interpreter._eval_placeholder,
    LambdaExpr: Interpreter._eval_lambda,
    ConstructorCall: Interpreter._eval_constructor_call,
    TupleExpr: Interpreter._eval_tuple,
    MatchExpr: Interpreter._eval_match_expr,
    TypedHole: Interpreter._eval_typed_hole,
    WithExpr: Interpreter._eval_with_expr,
    PropagateExpr: Interpreter._eval_propagate,
    ListComprehension: Interpreter._eval_list_comprehension,
    AwaitExpr: Interpreter._eval_await,
    _EvaluatedExpr: lambda _interpreter, expr, _env: expr.value,
}

_STMT_DISPATCH: dict[type, Any] = {
    LetStatement: Interpreter._exec_let,
    VarStatement: Interpreter._exec_var,
    TupleDestructureStatement: Interpreter._exec_tuple_destructure,
    PatternDestructureStatement: Interpreter._exec_pattern_destructure,
    AssignStatement: Interpreter._exec_assign,
    IndexAssignStatement: Interpreter._exec_index_assign,
    FieldAssignStatement: Interpreter._exec_field_assign,
    IfStatement: Interpreter._exec_if,
    WhileStatement: Interpreter._exec_while,
    ForStatement: Interpreter._exec_for,
    MatchStatement: Interpreter._exec_match,
    ReturnStatement: Interpreter._exec_return,
    BreakStatement: Interpreter._exec_break,
    ContinueStatement: Interpreter._exec_continue,
    ExpressionStatement: Interpreter._exec_expression_stmt,
    AssertStatement: Interpreter._exec_assert,
}


@dataclass
class _ExternCall(Statement):
    """The body the interpreter gives an extern function (proposal 0025)."""

    defn: FunctionDef = field(repr=False)

    def accept(self, visitor: Any) -> Any:  # pragma: no cover - never visited
        raise NotImplementedError


class _ExternEventLoop:
    """An event loop that opens with the first async extern call.

    It runs on a thread of its own when the caller's thread already has a
    running loop, as in an async application that embeds Geno.
    """

    def __init__(self) -> None:
        self._loop: Any = None
        self._thread: Any = None

    def run(self, coro: Any) -> Any:
        """Drive *coro* to completion."""
        import asyncio
        import builtins

        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            try:
                asyncio.get_running_loop()
            except builtins.RuntimeError:
                pass
            else:
                import concurrent.futures

                self._thread = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        return self._call(self._loop.run_until_complete, coro)

    def _call(self, function: Any, *args: Any) -> Any:
        if self._thread is None:
            return function(*args)
        return self._thread.submit(function, *args).result()

    def close(self) -> None:
        """Cancel the tasks that are left, as ``asyncio.run`` does, and close."""
        if self._loop is None:
            return
        try:
            self._call(self._shut_down)
        finally:
            if self._thread is not None:
                self._thread.shutdown()

    def _shut_down(self) -> None:
        import asyncio

        loop = self._loop
        try:
            tasks = asyncio.all_tasks(loop)
            for task in tasks:
                task.cancel()
            if tasks:
                loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())
        finally:
            loop.close()


def _function_body(defn: FunctionDef) -> list[Statement]:
    """The statements a call of *defn* runs: an extern's is its host call."""
    if defn.is_extern:
        return [_ExternCall(location=defn.location, defn=defn)]
    return defn.body


_STMT_DISPATCH[_ExternCall] = Interpreter._exec_extern


def _dispatch_via_mro(table: dict[type, Any], node: Any) -> Any:
    """Resolve a handler for subclasses of registered node types.

    Exact-type lookup misses for subclasses (the old isinstance chains
    accepted them), so walk the MRO to the nearest registered base.
    """
    for klass in type(node).__mro__[1:]:
        handler = table.get(klass)
        if handler is not None:
            return handler
    return None


# =============================================================================
# Convenience Functions
# =============================================================================


def interpret(
    source: str,
    filename: str = "<stdin>",
    check_examples: bool = True,
    max_recursion_depth: int | None = None,
) -> Any:
    """
    Parse and execute Geno source code.

    Args:
        source: Source code string
        filename: Filename for error messages
        check_examples: Whether to verify example clauses
        max_recursion_depth: Maximum call stack depth (default: 100)

    Returns:
        Result of main function, or None
    """
    from .lexer import Lexer
    from .parser import Parser
    from .typechecker import TypeChecker

    # Lex
    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()

    # Parse
    parser = Parser(tokens, source)
    program = parser.parse_program()

    # Type check
    checker = TypeChecker()
    checker.check_program(program)

    # Interpret
    interpreter = Interpreter(
        check_examples=check_examples, max_recursion_depth=max_recursion_depth
    )
    return interpreter.run(program)
