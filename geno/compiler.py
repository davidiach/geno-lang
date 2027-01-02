"""
Geno Compiler
=================

Compiles Geno source code to Python.
"""

import ast
import builtins as _python_builtins
import hashlib
import json
import keyword
import re
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, fields, is_dataclass
from functools import lru_cache
from io import StringIO
from typing import (
    TYPE_CHECKING,
    Collection,
    Iterable,
    Iterator,
    Optional,
    Sequence,
    cast,
)

from ._backend_fastpath import (
    APPEND_FAST_PATH_BUILTIN,
    LENGTH_FAST_PATH_BUILTIN,
    STRING_AFFIX_FAST_PATH_BUILTINS,
    STRING_CHAR_AT_FAST_PATH_BUILTIN,
    SUBSTRING_FAST_PATH_BUILTINS,
    has_len_fast_path,
    is_int_type,
    is_list_type,
    is_numeric_type,
    is_simple_fast_path_expr,
    is_string_type,
    needs_structural_equality,
)
from ._definition_index import collect_definitions
from ._module_names import resolve_module_names
from ._prelude_bindings import PRELUDE_BINDING_NAMES, PRELUDE_SOURCE_SHA256
from .ast_nodes import (  # Types; Expressions; Patterns; Statements; Definitions; Program
    FLOAT_PROMOTION_UNKNOWN,
    FORMAT_OPERATOR,
    SLICE_OPERATOR,
    AssertStatement,
    AssignStatement,
    ASTVisitor,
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
    TupleDestructureStatement,
    TupleExpr,
    TuplePattern,
    TypeAnnotation,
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
    else_if_chain,
    slice_bounds,
)

if TYPE_CHECKING:
    from .target_profile import TargetProfile
from .ast_nodes import EnsuresClause, RequiresClause
from .base_compiler import (
    TEST_REGISTRY_NAME,
    BackendCompileError,
    BaseCompiler,
    top_level_runtime_shadows,
    unrepresentable_field,
)
from .builtin_registry import (
    all_builtin_names,
    python_backend_builtin_helper_names,
    python_backend_builtin_name_map,
)
from .capabilities import ISOLATED_HOST_PRIVATE_NAMES
from .copy_elision import CopyElisionPlan
from .entrypoint import (
    EntrypointResultKind,
    _awaits_directly,
    classify_entrypoint_result,
    is_async_execution_form,
)
from .execution_limits import DEFAULT_MAX_RECURSION_DEPTH
from .extern import python_binding
from .float_promotion import float_shape
from .host_names import HOST_NAME_SUFFIX, geno_runtime_names
from .manifest import validate_module_name
from .parser_patterns import pattern_bound_names
from .project_graph import module_display_name
from .runtime_prelude import RUNTIME_PRELUDE
from .runtime_report import (
    ASSERT_OPERAND_LIMIT,
    TRACE_AWAIT_KEY,
    TRACE_CALL_KEY,
    TRACE_TABLE_PLACEHOLDER,
)
from .runtime_report import TraceRecorder as _TraceRecorder
from .tail_calls import TailCallPlan, plan_tail_calls
from .tokens import SourceLocation
from .types import AsyncType, FloatType, FuncType, TupleType


@dataclass
class _BlockScope:
    """One Geno block scope while compiling a function body.

    ``names`` are the Geno names bound directly in this block; ``overrides``
    maps each binding to its Python name, including fresh names for shadows.
    """

    names: set[str] = field(default_factory=set)
    overrides: dict[str, str] = field(default_factory=dict)


# Names defined in the runtime prelude that must not be shadowed by user code.
def _python_prelude_binding_names(source: str) -> frozenset[str]:
    """Reuse generated bindings only for the exact compiler-owned prelude."""
    if hashlib.sha256(source.encode("utf-8")).hexdigest() == PRELUDE_SOURCE_SHA256:
        return PRELUDE_BINDING_NAMES
    return _uncached_python_prelude_binding_names(source)


def _uncached_python_prelude_binding_names(source: str) -> frozenset[str]:
    """Return every module-scope name bound by the generated Python prelude."""
    names: set[str] = set()

    def add_target(target: ast.expr) -> None:
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                add_target(element)

    def visit_statements(statements: list[ast.stmt]) -> None:
        for statement in statements:
            if isinstance(
                statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                names.add(statement.name)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                for target in targets:
                    add_target(target)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                for alias in statement.names:
                    names.add(alias.asname or alias.name.split(".", 1)[0])
            elif isinstance(statement, (ast.For, ast.AsyncFor)):
                add_target(statement.target)
                visit_statements(statement.body)
                visit_statements(statement.orelse)
            elif isinstance(statement, (ast.With, ast.AsyncWith)):
                for item in statement.items:
                    if item.optional_vars is not None:
                        add_target(item.optional_vars)
                visit_statements(statement.body)
            elif isinstance(statement, ast.If):
                visit_statements(statement.body)
                visit_statements(statement.orelse)
            elif isinstance(statement, (ast.While, ast.Try)):
                visit_statements(statement.body)
                visit_statements(statement.orelse)
                if isinstance(statement, ast.Try):
                    visit_statements(statement.finalbody)
                    for handler in statement.handlers:
                        if handler.name:
                            names.add(handler.name)
                        visit_statements(handler.body)
            elif isinstance(statement, ast.Match):
                for case in statement.cases:
                    visit_statements(case.body)

    visit_statements(ast.parse(source).body)
    return frozenset(names)


_PYTHON_EMITTED_LOCAL_HELPER_NAMES = frozenset(
    {
        "_builtin_max",
        "_builtin_min",
        "_geno_format",
        "_object_setattr",
        "_promote_float_shape",
        "_promote_int_to_float",
    }
)
_PYTHON_EMITTED_HOST_INTRINSIC_NAMES = frozenset(
    {
        "IndexError",
        "RuntimeError",
        "bool",
        "getattr",
        "isinstance",
        "len",
        "list",
        "print",
        "str",
        "type",
    }
)
_PYTHON_HOST_INTRINSIC_NAMES = frozenset(dir(_python_builtins))
_PYTHON_FIXED_GLOBAL_NAMES = frozenset(
    {
        "__name__",
        "asyncio",
        "_geno_entry_main",
        "_geno_run_deep",
        # The runtime trace table and its anchor (proposal 0018), and the
        # standalone guard's handler binding.
        "_GENO_TRACE",
        "_geno_trace_anchor",
        "_geno_uncaught",
    }
)


# Shadowing these could disable safety mechanisms (get_field, _safe_div) or
# corrupt core type definitions (Constructor, Some, Ok, Err).
_PYTHON_LOCAL_RESERVED_NAMES = (
    frozenset(
        {
            # Security-critical functions
            "get_field",
            "_geno_own_field",
            "_geno_own_index",
            "_geno_own_step",
            "_geno_put_back",
            "_geno_unshared_part",
            "_geno_slice",
            "_geno_format_spec",
            "_GenoTailCall",
            "_safe_index",
            "_safe_index_set",
            "_safe_div",
            "_safe_sub",
            "_safe_mod",
            "_numeric_mod",
            "_int_div",
            "_int_mod",
            "_float_div",
            "_div_zero",
            "_int_oob",
            "_check_int_bits",
            "_MAX_INTEGER_BITS",
            "_list_size_exceeded",
            "_safe_add",
            "_safe_mul",
            "_safe_pow",
            "_safe_bitand",
            "_safe_bitxor",
            "_safe_lshift",
            "_safe_rshift",
            "_safe_invert",
            "_require_safe_js_int",
            "_require_int_bit_limit",
            "_check_collection_size",
            "_check_collection_kind",
            "_check_value_size",
            "_GenoFString",
            "_MAX_COLLECTION_SIZE",
            "_geno_run_async",
            "_GenoAsync",
            "_geno_async_function",
            "match_constructor",
            "_BLOCKED_FIELD_NAMES",
            # Core type infrastructure
            "_GenoArray",
            "Constructor",
            "Some",
            "_None",
            "None_",
            "Ok",
            "Err",
            # Imported modules used by prelude
            "math",
            "deepcopy",
            "_geno_deepcopy",
            "dataclass",
            "_dataclasses_fields",
            "_dataclasses_replace",
            "_runtime_codecs",
            "_runtime_posixpath",
            "_runtime_random",
            "_runtime_time",
            # Typed hole helper
            "_typed_hole",
            # Mutable collection types
            "_GenoSet",
            # ? operator support
            "_propagate",
            "_PropagateReturn",
            # contracts and panics
            "_GenoContractViolation",
            "_geno_contract_violation",
            "_geno_assertion_error",
            "_GENO_MISSING",
            "_geno_panic",
            "_geno_named_constructor",
        }
    )
    | _PYTHON_EMITTED_LOCAL_HELPER_NAMES
    | _PYTHON_EMITTED_HOST_INTRINSIC_NAMES
    | python_backend_builtin_helper_names()
    # The isolated `geno run` worker's private host channel (proposal 0013).
    # The worker rejects every binding of these names, so parameters, loop
    # variables and pattern bindings are refused here, before launch.
    | ISOLATED_HOST_PRIVATE_NAMES
)


RESERVED_PRELUDE_NAMES = (
    (_python_prelude_binding_names(RUNTIME_PRELUDE) - frozenset(all_builtin_names()))
    | _PYTHON_LOCAL_RESERVED_NAMES
    | _PYTHON_FIXED_GLOBAL_NAMES
    | _PYTHON_HOST_INTRINSIC_NAMES
)
_PYTHON_DIRECT_REFERENCE_RESERVED_NAMES = (
    RESERVED_PRELUDE_NAMES - _PYTHON_HOST_INTRINSIC_NAMES
)
_PYTHON_PROJECT_RESERVED_NAMES = (
    RESERVED_PRELUDE_NAMES - _PYTHON_HOST_INTRINSIC_NAMES
) | _PYTHON_EMITTED_HOST_INTRINSIC_NAMES


def _expose_await(comprehension: str) -> str:
    """Await in the expression around a comprehension that awaits.

    Python 3.10 does not infer from an inner comprehension that the one around
    it is asynchronous too, and rejects the pair; an await outside the inner
    one marks both.
    """
    return f"(await _awaited({comprehension}))"


def _is_scalar_type(annotation: TypeAnnotation) -> bool:
    """Whether a value of this written type holds no other value."""
    return (
        isinstance(annotation, SimpleType)
        and not annotation.type_params
        and annotation.name in ("Int", "Float", "Bool", "String", "Bytes", "Unit")
    )


def is_python_dunder_name(name: str) -> bool:
    """Report whether *name* has the ``__x__`` form Python keeps for itself.

    Python reserves every such name for the interpreter, and compiled
    Python's namespace depends on several: ``__builtins__`` supplies every
    function's builtins, ``__name__`` decides whether ``main`` runs, and
    ``__spec__`` and ``__loader__`` drive imports. A program binding one
    would break the runtime, so the form is reserved rather than a list
    that could miss a name.
    """
    return name.startswith("__") and name.endswith("__") and name.strip("_") != ""


class _WithPythonDunderNames(Collection[str]):
    """Reserved names plus every ``__x__`` name (see is_python_dunder_name)."""

    def __init__(self, names: Collection[str]) -> None:
        self._names = frozenset(names)

    def __contains__(self, name: object) -> bool:
        return name in self._names or (
            isinstance(name, str) and is_python_dunder_name(name)
        )

    def __iter__(self) -> Iterator[str]:
        return iter(self._names)

    def __len__(self) -> int:
        return len(self._names)


# Python keywords that are valid Geno identifiers but would produce invalid
# Python if emitted verbatim.  We mangle them by appending "_kw".
_PYTHON_KEYWORDS: frozenset[str] = frozenset(keyword.kwlist) | frozenset(
    getattr(keyword, "softkwlist", [])
)


def compiled_python_name(program: Program, name: str) -> str:
    """The name a single-file program's top-level `name` has in compiled Python."""
    if name in top_level_runtime_shadows(program):
        return f"{name}{HOST_NAME_SUFFIX}"
    return Compiler._target_name(name)


def _exposed_python_name(name: str) -> str:
    """The module-level name of a compiled project's entry-module member.

    Every runtime name is renamed, also one the entry module only re-exports:
    the assignment must not replace the runtime's own definition.
    """
    if name in geno_runtime_names():
        return f"{name}{HOST_NAME_SUFFIX}"
    return Compiler._target_name(name)


@lru_cache(maxsize=1)
def _python_host_names() -> frozenset[str]:
    """Host and runtime names a Geno identifier is renamed away from (0011).

    Underscored runtime internals such as ``_GENO_CAPS`` stay rejected instead.
    """
    names = (RESERVED_PRELUDE_NAMES | _PYTHON_PROJECT_RESERVED_NAMES) - (
        geno_runtime_names() | _PYTHON_KEYWORDS
    )
    return frozenset(name for name in names if not name.startswith("_"))


# ---------------------------------------------------------------------------
# Integer-limit contract of the compiled Python backend
#
# The compiled backend enforces the runtime-configurable integer bit
# ceiling (_GENO_MAX_INTEGER_BITS) with one DELIBERATE, documented
# relaxation chosen for performance (see benchmarks/RESULTS.md):
#
#   Values produced by Int +/- with a small constant addend, and integer
#   literals at or below _RAW_INT_LITERAL_MAX_BITS, are not re-checked at
#   every evaluation. Under a host-tightened limit they can therefore
#   exceed the configured ceiling by one bit per operation (the
#   interpreter and the generic _safe_* helpers raise instead).
#
# This cannot become an integer bomb: constant addends grow a value
# linearly, so its bit length grows logarithmically — from any checked
# value, exceeding the default 33,219-bit ceiling would take ~2**33187
# operations. Every other producer (var+var arithmetic, *, **, shifts,
# bitwise ops, all runtime helpers and collections) checks the configured
# limit exactly, so relaxed values re-trip the limit at the next guarded
# use. Under the default limit the relaxation is unobservable.
# ---------------------------------------------------------------------------

# Integer literals at or below this bit length compile to raw Python
# constants with no runtime size check: they are provably below every
# integer-bits limit configured in practice (the runtime default is 33,219
# bits and the tightest sandbox override exercised is 64), and a constant
# cannot grow at runtime (the JS backend likewise emits literals raw under
# a compile-time bound). Literals above this keep the runtime guard.
_RAW_INT_LITERAL_MAX_BITS = 63

# Int + and - skip the integer-bits guard entirely when one operand is an
# integer literal at or below this bit length (the relaxation described
# above; * always keeps its guard because it doubles the bit length per
# operation, a real growth vector).
_GROWTH_FREE_ADDEND_MAX_BITS = 32

# The operators of a left-associative chain compiled into one nested Python
# expression. Each nests up to three parentheses, and CPython's tokenizer
# rejects more than 200 in all.
_MAX_NESTED_OPERATORS = 25


# ---------------------------------------------------------------------------
# Runtime trace table (proposal 0018, section 8)
# ---------------------------------------------------------------------------
#
# A compiled program with a `main` starts its generated body with an anchor
# function and one string constant, `_GENO_TRACE`, which maps host lines back
# to Geno source. The table format and its writer (`TraceRecorder`) live in
# geno/runtime_report.py, shared with the JavaScript backend; host lines count
# from the anchor's `def` line (line 0).

_TRACE_TABLE_PLACEHOLDER = TRACE_TABLE_PLACEHOLDER
_TRACE_ANCHOR_LINES = (
    f"def _geno_trace_anchor(): pass\n_GENO_TRACE = {_TRACE_TABLE_PLACEHOLDER}\n"
)
# The host callee a compiled call names: a plain identifier, or a module
# function reached through its namespace object.
_TRACE_CALLEE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_TRACE_MODULE_CALLEE = re.compile(
    r"get_field\([A-Za-z_][A-Za-z0-9_]*, '([A-Za-z_][A-Za-z0-9_]*)'\)\Z"
)
_TRACE_LEADING_HELPER = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\(")
# The runtime helpers an inlined builtin can still fail in.
_FAST_PATH_TRACE_KEYS = {
    LENGTH_FAST_PATH_BUILTIN: ("_int_oob", "_require_int_bit_limit"),
    APPEND_FAST_PATH_BUILTIN: ("_list_size_exceeded",),
}


class CompileError(BackendCompileError):
    """Raised when compilation detects an unsafe or invalid program."""


class Compiler(BaseCompiler, ASTVisitor):
    """
    Compiles Geno AST to Python source code.

    Example:
        compiler = Compiler()
        python_code = compiler.compile(program)
    """

    def __init__(self):
        super().__init__()
        self._active_loop_vars: list[str] = []
        # Types sharing their name with one of several variants, mapped to the
        # variant names; annotations spell out their Union (#128).
        # Types whose name a constructor binds: their annotations spell out
        # the type's own constructors instead.
        self._constructor_named_types: dict[str, list[str]] = {}
        self._loop_capture_names: list[set[str]] = []
        # The statements of the function being compiled, and the names bound by
        # its blocks compiled so far; see `_outlives_its_block`.
        self._function_statements: Sequence[Statement] = ()
        self._function_lambda_names: set[str] | None = None
        self._closed_block_names: set[str] = set()
        self._name_overrides: list[dict[str, str]] = []
        # Depth counter: >0 while compiling a comprehension's iterable
        # expression, where Python forbids assignment expressions, so the
        # inline integer guard must fall back to its call form.
        self._in_comprehension_iterable = 0
        # Stack of active block scopes for the function being compiled.
        # Python has no block scope, so a `let` inside a nested Geno block
        # would otherwise overwrite a same-named binding from an enclosing
        # block.  The interpreter and the JS backend both shadow instead
        # (see `test_shadowing`), so nested bindings are renamed here.
        self._block_scopes: list[_BlockScope] = []
        self._nonlocal_param_names: set[str] = set()
        # Proposal 0018: the trace table of the program being compiled (only
        # a program with a `main` has one). A compiled artifact stores paths
        # relative to the entry file's directory; the default `geno run` lane
        # keeps the frontend's paths, as `--unsafe` prints them.
        self._trace: _TraceRecorder | None = None
        self.trace_absolute_paths = False
        # Proposal 0022: the self tail calls of the function being compiled,
        # by node identity, and that function's parameter names. A call in
        # the first set assigns the parameters and continues the body loop;
        # one in the second returns a `_GenoTailCall` to the trampoline.
        self._tail_loop_calls: dict[int, FunctionCall] = {}
        self._tail_trampoline_calls: set[int] = set()
        self._tail_params: list[Parameter] = []

    def _begin_trace(self, entry_filename: str | None) -> int:
        """Start the trace table; returns where the anchor starts."""
        self._trace = _TraceRecorder(
            entry_filename, absolute_paths=self.trace_absolute_paths
        )
        anchor_at = self.output.tell()
        self._write(_TRACE_ANCHOR_LINES)
        return anchor_at

    def _finish_trace(self, text: str, anchor_at: int) -> str:
        trace = self._trace
        self._trace = None
        if trace is None:
            return text
        resolved = trace.resolve(text, anchor_at)
        if "\0geno-trace" in resolved:
            raise CompileError("internal error: unresolved runtime trace marker")
        return resolved

    def _trace_end_of_body(self) -> None:
        if self._trace is not None:
            self._write(self._trace.marker("E", 0))

    def _trace_candidate(
        self, key: str | None, location: SourceLocation | None
    ) -> None:
        """Record a candidate site of the current statement (proposal 0018)."""
        trace = self._trace
        if trace is not None and key is not None:
            trace.candidate(key, location)

    def _trace_indirect_call(
        self, function: Expression, location: SourceLocation | None
    ) -> None:
        """Record a call through a function value (proposal 0018, section 8)."""
        if self._trace is not None and self._is_indirect_callee(function):
            self._trace_candidate(TRACE_CALL_KEY, location)

    def _trace_callee(self, func: str) -> str | None:
        """The host callee a compiled call expression *func* names, if known."""
        for target, alias in self._global_aliases.items():
            if alias == func:
                return target
        if _TRACE_CALLEE.match(func):
            return func
        match = _TRACE_MODULE_CALLEE.match(func)
        if match is not None:
            return self._mangle_name(match.group(1))
        return None

    @contextmanager
    def _traced_statement(self, location: SourceLocation | None) -> Iterator[None]:
        """Attribute the lines written inside to a statement at *location*."""
        trace = self._trace
        if trace is None:
            yield
            return
        trace.stack.append(trace.statement(location))
        self._write(trace.marker("S", trace.stack[-1]))
        try:
            yield
        finally:
            trace.stack.pop()
            # An enclosing statement resumes after a nested one; lines after
            # a function body's last statement belong to no statement.
            self._write(trace.marker("S", trace.stack[-1] if trace.stack else -1))

    @contextmanager
    def _function_scope(
        self,
        param_names: Iterable[str] = (),
        statements: Sequence[Statement] = (),
        *,
        nonlocal_params: Iterable[str] = (),
    ) -> Iterator[None]:
        """Open the outermost scope of a function or lambda body.

        A Python ``def``/``lambda`` already introduces a real scope, so an
        inner body starts from a clean stack: a `let` inside it shadows an
        outer binding through Python's own scoping and needs no renaming.
        """
        saved = self._block_scopes
        saved_loop_captures = self._loop_capture_names
        saved_loop_vars = self._active_loop_vars
        saved_nonlocals = self._nonlocal_param_names
        saved_function = (
            self._function_statements,
            self._function_lambda_names,
            self._closed_block_names,
        )
        self._function_statements = statements
        self._function_lambda_names = None
        self._closed_block_names = set()
        self._block_scopes = []
        self._loop_capture_names = []
        self._active_loop_vars = []
        self._nonlocal_param_names = {
            self._mangle_name(name) for name in nonlocal_params
        }
        try:
            with self._block_scope():
                for name in param_names:
                    self._block_scopes[-1].names.add(name)
                    self._block_scopes[-1].overrides[name] = self._mangle_name(name)
                self._initialize_module_constant_shadows(statements)
                yield
        finally:
            self._block_scopes = saved
            self._loop_capture_names = saved_loop_captures
            self._active_loop_vars = saved_loop_vars
            self._nonlocal_param_names = saved_nonlocals
            (
                self._function_statements,
                self._function_lambda_names,
                self._closed_block_names,
            ) = saved_function

    @contextmanager
    def _block_scope(
        self,
        bound_names: Iterable[str] = (),
        statements: Sequence[Statement] = (),
    ) -> Iterator[None]:
        """Open a nested Geno block scope (an if/while/for/match/try body).

        *statements* is unused here — it exists for the JS backend, which
        needs to look ahead for a name the block re-binds.
        """
        scope = _BlockScope()
        self._block_scopes.append(scope)
        self._name_overrides.append(scope.overrides)
        try:
            for name in bound_names:
                self._declare_block_binding(name)
            self._initialize_module_constant_shadows(statements)
            yield
        finally:
            self._name_overrides.pop()
            self._block_scopes.pop()
            self._closed_block_names |= scope.names

    def _initialize_module_constant_shadows(
        self, statements: Sequence[Statement]
    ) -> None:
        for name in sorted(self._direct_binding_names(statements)):
            outer = self._active_module_bindings.get(name)
            if (
                name in self._module_constant_names
                and self._compiled_identifier_name(name) == outer
            ):
                # Module constants are immutable. Initialize the eventual
                # local cell with the outer value so closures created before
                # the declaration still observe its later same-scope rebind.
                target = self._declare_block_binding(name)
                self._writeln(f"{target} = {outer}")

    def _outlives_its_block(self, name: str) -> bool:
        """Whether a lambda may still read a finished block's binding of *name*.

        A Geno block is no Python scope, so the lambda would read a later
        binding that had the same Python name.
        """
        if name not in self._closed_block_names:
            return False
        if self._function_lambda_names is None:
            self._function_lambda_names = self._loop_lambda_names(
                self._function_statements
            )
        return name in self._function_lambda_names

    def _declare_block_binding(self, name: str) -> str:
        """Return the Python name a `let`/`var` in the current block binds.

        A binding that shadows one from an *enclosing* block gets a fresh
        name, registered as an override so later references in this block
        resolve to it.  Re-binding in the *same* block keeps the existing
        name, matching the interpreter and the Python backend, which both
        treat that as a rebind rather than a new binding.
        """
        if not self._block_scopes:
            return self._mangle_name(name)
        current = self._block_scopes[-1]
        if name in current.names:
            return current.overrides.get(name, self._mangle_name(name))
        current.names.add(name)
        if any(name in captures for captures in self._loop_capture_names):
            # Each execution of this lexical block owns a distinct binding.
            # A cell keeps same-iteration rebinding/mutation visible to every
            # closure, while later loop iterations allocate fresh cells.
            cell = self._fresh_temp()
            self._writeln(f"{cell} = [None]")
            current.overrides[name] = f"{cell}[0]"
            return current.overrides[name]
        if self._outlives_its_block(name) or any(
            name in overrides for overrides in self._name_overrides[:-1]
        ):
            renamed: str = self._fresh_temp()
            current.overrides[name] = renamed
            return renamed
        # A function-local declaration must also mask capture overrides from
        # an enclosing function, whose scope stack was suspended.
        compiled_name = self._mangle_name(name)
        current.overrides[name] = compiled_name
        return compiled_name

    def _compiled_identifier_name(self, name: str) -> str:
        """Resolve an identifier, honoring scoped capture/shadow overrides."""
        for overrides in reversed(self._name_overrides):
            resolved = overrides.get(name)
            if resolved is not None:
                return resolved
        return self._global_reference(name)

    def _emit_global_alias(self, alias: str, target: str) -> None:
        self._writeln(f"{alias} = {target}")

    @contextmanager
    def _with_name_overrides(self, overrides: dict[str, str]) -> Iterator[None]:
        self._name_overrides.append(overrides)
        try:
            yield
        finally:
            self._name_overrides.pop()

    @contextmanager
    def _with_shadowed_bindings(self, names: list[str]) -> Iterator[None]:
        shadowed = {name: self._mangle_name(name) for name in names}
        if shadowed:
            with self._with_name_overrides(shadowed):
                yield
        else:
            yield

    @contextmanager
    def _expression_scope(self, overrides: dict[str, str]) -> Iterator[None]:
        """Scope names bound inside one Python expression, by Geno name.

        A lambda in that expression may become a `def` ahead of the whole
        statement, where Python cannot see them. They are immutable, so
        capturing their values at lambda creation is sufficient; statement
        loops use cells.
        """
        outer_loop_vars = self._active_loop_vars
        self._active_loop_vars = [*outer_loop_vars, *overrides]
        try:
            with self._with_name_overrides(overrides):
                yield
        finally:
            self._active_loop_vars = outer_loop_vars

    @contextmanager
    def _comprehension_scope(self, variable: str) -> Iterator[str]:
        """Scope a comprehension's variable, yielding its Python name.

        CPython 3.12+ inlines a comprehension into the enclosing function
        (PEP 709). A lambda beside it that reads an outer variable of the same
        name then finds the comprehension's, so a shadowing variable is renamed.
        """
        name = self._mangle_name(variable)
        if any(variable in overrides for overrides in self._name_overrides):
            name = self._fresh_temp()
        with self._expression_scope({variable: name}):
            yield name

    def _collect_loop_var_refs_in_value(
        self,
        value: object,
        bound: set[str],
        referenced: set[str],
        active: set[str],
    ) -> None:
        if isinstance(value, Expression):
            self._collect_loop_var_refs_in_expr(value, bound, referenced, active)
            return
        if isinstance(value, Statement):
            self._collect_loop_var_refs_in_statements(
                [value], bound, referenced, active
            )
            return
        if isinstance(value, Pattern):
            return
        if isinstance(value, list):
            for item in value:
                self._collect_loop_var_refs_in_value(item, bound, referenced, active)
            return
        if isinstance(value, tuple):
            for item in value:
                self._collect_loop_var_refs_in_value(item, bound, referenced, active)
            return
        if hasattr(value, "__dict__"):
            for nested in vars(value).values():
                self._collect_loop_var_refs_in_value(nested, bound, referenced, active)

    def _collect_loop_var_refs_in_expr(
        self,
        expr: Expression | None,
        bound: set[str],
        referenced: set[str],
        active: set[str],
    ) -> None:
        if expr is None:
            return
        if isinstance(expr, Identifier):
            if (
                expr.name in active
                and expr.name not in bound
                and not (expr._global_callee or expr._trait)
            ):
                referenced.add(expr.name)
            return
        if isinstance(expr, LambdaExpr):
            lambda_bound = set(bound)
            lambda_bound.update(param.name for param in expr.params)
            if expr.block_body is not None:
                self._collect_loop_var_refs_in_statements(
                    expr.block_body, lambda_bound, referenced, active
                )
            elif expr.body is not None:
                self._collect_loop_var_refs_in_expr(
                    expr.body, lambda_bound, referenced, active
                )
            return
        if isinstance(expr, ListComprehension):
            self._collect_loop_var_refs_in_expr(
                expr.iterable, bound, referenced, active
            )
            comp_bound = set(bound)
            comp_bound.add(expr.variable)
            self._collect_loop_var_refs_in_expr(
                expr.element_expr, comp_bound, referenced, active
            )
            self._collect_loop_var_refs_in_expr(
                expr.condition, comp_bound, referenced, active
            )
            return

        for value in vars(expr).values():
            self._collect_loop_var_refs_in_value(value, bound, referenced, active)

    def _collect_loop_var_refs_in_statements(
        self,
        statements: list[Statement],
        bound: set[str],
        referenced: set[str],
        active: set[str],
    ) -> None:
        scope = set(bound)
        for stmt in statements:
            if isinstance(stmt, LetStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                scope.add(stmt.name)
                continue
            if isinstance(stmt, VarStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                scope.add(stmt.name)
                continue
            if isinstance(stmt, TupleDestructureStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                scope.update(stmt.names)
                continue
            if isinstance(stmt, PatternDestructureStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                scope.update(pattern_bound_names(stmt.pattern))
                continue
            if isinstance(stmt, AssignStatement):
                if stmt.target in active and stmt.target not in scope:
                    referenced.add(stmt.target)
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                continue
            if isinstance(stmt, IndexAssignStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.target, scope, referenced, active
                )
                self._collect_loop_var_refs_in_expr(
                    stmt.index, scope, referenced, active
                )
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                continue
            if isinstance(stmt, FieldAssignStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.target, scope, referenced, active
                )
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                continue
            if isinstance(stmt, ExpressionStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.expression, scope, referenced, active
                )
                continue
            if isinstance(stmt, ReturnStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.value, scope, referenced, active
                )
                continue
            if isinstance(stmt, IfStatement):
                chain = else_if_chain(stmt)
                for link in chain:
                    self._collect_loop_var_refs_in_expr(
                        link.condition, scope, referenced, active
                    )
                    self._collect_loop_var_refs_in_statements(
                        link.then_body, set(scope), referenced, active
                    )
                self._collect_loop_var_refs_in_statements(
                    chain[-1].else_body, set(scope), referenced, active
                )
                continue
            if isinstance(stmt, WhileStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.condition, scope, referenced, active
                )
                self._collect_loop_var_refs_in_statements(
                    stmt.body, set(scope), referenced, active
                )
                continue
            if isinstance(stmt, ForStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.iterable, scope, referenced, active
                )
                loop_scope = set(scope)
                loop_scope.add(stmt.variable)
                self._collect_loop_var_refs_in_statements(
                    stmt.body, loop_scope, referenced, active
                )
                continue
            if isinstance(stmt, MatchStatement):
                self._collect_loop_var_refs_in_expr(
                    stmt.scrutinee, scope, referenced, active
                )
                for arm in stmt.arms:
                    arm_scope = set(scope)
                    arm_scope.update(self._pattern_bound_names(arm.pattern))
                    self._collect_loop_var_refs_in_expr(
                        arm.guard, arm_scope, referenced, active
                    )
                    self._collect_loop_var_refs_in_statements(
                        arm.body, arm_scope, referenced, active
                    )
                continue

            for value in vars(stmt).values():
                self._collect_loop_var_refs_in_value(value, scope, referenced, active)

    @staticmethod
    def _loop_lambda_names(statements: Sequence[Statement]) -> set[str]:
        """Find names whose loop-local bindings may escape through a lambda.

        This is deliberately conservative about shadowing: an extra cell is
        harmless, while the existing lexical reference walk below determines
        precisely which bindings each individual lambda captures.
        """
        names: set[str] = set()
        pending: list[tuple[object, bool]] = [(statements, False)]
        while pending:
            node, in_lambda = pending.pop()
            in_lambda = in_lambda or isinstance(node, LambdaExpr)
            if in_lambda and isinstance(node, Identifier):
                names.add(node.name)
            elif in_lambda and isinstance(node, AssignStatement):
                names.add(node.target)
            if isinstance(node, (list, tuple)):
                pending.extend((item, in_lambda) for item in node)
            elif is_dataclass(node) and not isinstance(node, type):
                pending.extend(
                    (getattr(node, item.name), in_lambda) for item in fields(node)
                )
        return names

    def _captured_loop_vars_in_lambda(self, expr: LambdaExpr) -> list[str]:
        active_loop_vars: list[str] = []
        seen: set[str] = set()
        cell_names = {
            name
            for scope in self._name_overrides
            for name in scope
            if self._compiled_identifier_name(name).endswith("[0]")
        }
        for name in [*self._active_loop_vars, *sorted(cell_names)]:
            if name not in seen:
                active_loop_vars.append(name)
                seen.add(name)
        if not active_loop_vars:
            return []

        referenced: set[str] = set()
        lambda_bound = {param.name for param in expr.params}
        if expr.block_body is not None:
            self._collect_loop_var_refs_in_statements(
                expr.block_body, lambda_bound, referenced, set(active_loop_vars)
            )
        elif expr.body is not None:
            self._collect_loop_var_refs_in_expr(
                expr.body, lambda_bound, referenced, set(active_loop_vars)
            )
        return [name for name in active_loop_vars if name in referenced]

    # Geno builtin names that map to suffixed Python names to avoid
    # colliding with Python builtins.
    _BUILTIN_NAME_MAP: dict[str, str] = python_backend_builtin_name_map()

    @staticmethod
    def _target_name(name: str) -> str:
        """Mangle a Geno identifier so it is a valid, non-keyword Python name."""
        mapped = Compiler._BUILTIN_NAME_MAP.get(name)
        if mapped is not None:
            return mapped
        if name in _PYTHON_KEYWORDS:
            return f"{name}_kw"
        if name in _python_host_names():
            # `len`, `list`, `T`: a host or runtime name (see host_names.py).
            return f"{name}{HOST_NAME_SUFFIX}"
        return name

    @staticmethod
    def _emit_python_string_literal(value: str) -> str:
        """Escape *value* and wrap it in double quotes for Python source."""
        import re as _re

        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
            .replace("\0", "\\0")
        )
        escaped = _re.sub(
            r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]",
            lambda m: f"\\x{ord(m.group()):02x}",
            escaped,
        )
        return f'"{escaped}"'

    def compile(self, program: Program) -> str:
        """
        Compile a Geno program to Python.

        Args:
            program: The program AST

        Returns:
            Python source code as a string
        """
        self.output = StringIO()
        self.indent_level = 0
        self._trace = None
        self._reset_definition_state()
        self._shadow_runtime_names(program)
        self._active_module_bindings = {}
        self._reserve_user_temp_names(program)

        # Write runtime prelude
        self.output.write(RUNTIME_PRELUDE)
        self._registers_json_constructors = self._uses_typed_json([program])
        self._copy_elision_plan = CopyElisionPlan.analyze([program])
        self._test_module = None
        if self.test_cases is not None:
            self.output.write(f"\n{TEST_REGISTRY_NAME} = []\n")

        main_defn = next(
            (
                d
                for d in program.definitions
                if isinstance(d, FunctionDef) and d.name == self.entry_name
            ),
            None,
        )
        # A program with a `main` or a test-harness build starts its body with
        # the trace table's anchor (proposal 0018), so a capability assignment
        # spliced in before the body never shifts a host line the table records.
        anchor_at = (
            self._begin_trace(self._entry_trace_filename(program, main_defn))
            if main_defn is not None or self.test_cases is not None
            else -1
        )

        # First pass: collect type, function, trait, and impl definitions
        collect_definitions(program, into=self._definition_index)

        self._validate_runtime_name_collisions(
            program,
            _WithPythonDunderNames(RESERVED_PRELUDE_NAMES - _python_host_names()),
            _WithPythonDunderNames(_PYTHON_LOCAL_RESERVED_NAMES - _python_host_names()),
            CompileError,
            direct_reference_reserved_names=_WithPythonDunderNames(
                _PYTHON_DIRECT_REFERENCE_RESERVED_NAMES - _python_host_names()
            ),
        )
        self._validate_renamed_identifiers(program, CompileError)

        self._compile_module_constants(program)

        self._collect_constructor_named_types(program)

        # Compile all definitions
        for defn in program.definitions:
            if isinstance(defn, TypeDef):
                self._compile_type_def(defn)
            elif isinstance(defn, FunctionDef):
                self._compile_function_def(defn)
            elif isinstance(defn, ImplDef):
                self._compile_impl_def(defn)
            elif isinstance(defn, ImportStatement):
                if defn.alias:
                    alias = self._mangle_name(defn.alias)
                    self.output.write(f"{alias} = {defn.module_name}\n")
            # A TestBlock is compiled only in a test-harness build, below.

        self._register_test_blocks(program)
        self._emit_trait_dispatchers()
        self._emit_global_aliases()

        # Add main call if 'main' was defined
        if main_defn is not None and self.test_cases is None:
            self._trace_end_of_body()
            self.output.write(
                _compiled_main_guard(
                    is_async=is_async_execution_form(main_defn),
                    main_name=self._mangle_name(self.entry_name),
                    kind=classify_entrypoint_result(program, entry=self.entry_name),
                )
            )
        elif self.test_cases is not None:
            self._trace_end_of_body()

        return self._finish_trace(str(self.output.getvalue()), anchor_at)

    def compile_project(self, dep_graph) -> str:
        """Compile all modules in a DependencyGraph to a single Python file.

        Modules are emitted in topological order (dependencies first).
        The runtime prelude is written once at the top.
        """
        self.output = StringIO()
        self.indent_level = 0
        self._trace = None
        self._reset_definition_state()
        self._active_module_bindings = {}
        for program in dep_graph.parsed.values():
            self._shadow_runtime_names(program)
            self._reserve_user_temp_names(program)

            self._validate_runtime_name_collisions(
                program,
                _WithPythonDunderNames(
                    _PYTHON_PROJECT_RESERVED_NAMES - _python_host_names()
                ),
                _WithPythonDunderNames(
                    _PYTHON_LOCAL_RESERVED_NAMES - _python_host_names()
                ),
                CompileError,
                top_level_dispatchers_share_scope=False,
                direct_reference_reserved_names=_WithPythonDunderNames(
                    _PYTHON_DIRECT_REFERENCE_RESERVED_NAMES - _python_host_names()
                ),
            )
        for mod_name in dep_graph.sorted_modules:
            try:
                validate_module_name(mod_name)
            except ValueError as exc:
                raise CompileError(str(exc)) from exc
            if mod_name in _PYTHON_KEYWORDS:
                raise CompileError(
                    f"Invalid Python module name '{mod_name}': reserved keyword"
                )
            if (
                mod_name in RESERVED_PRELUDE_NAMES
                and mod_name not in _PYTHON_HOST_INTRINSIC_NAMES
            ):
                raise CompileError(f"'{mod_name}' is a reserved runtime module name")
        module_bindings = {
            mod_name: self._fresh_temp() for mod_name in dep_graph.sorted_modules
        }
        # Write runtime prelude once
        self.output.write(RUNTIME_PRELUDE)

        entrypoint = dep_graph.start_module
        entry_main = next(
            (
                defn
                for defn in dep_graph.parsed[entrypoint].definitions
                if isinstance(defn, FunctionDef) and defn.name == self.entry_name
            ),
            None,
        )
        if self.test_cases is not None:
            self.output.write(f"\n{TEST_REGISTRY_NAME} = []\n")
        anchor_at = (
            self._begin_trace(
                self._entry_trace_filename(dep_graph.parsed.get(entrypoint), entry_main)
            )
            if entry_main is not None or self.test_cases is not None
            else -1
        )
        self._registers_json_constructors = self._uses_typed_json(
            dep_graph.parsed.values()
        )
        self._copy_elision_plan = CopyElisionPlan.analyze(dep_graph.parsed.values())
        main_defn = None
        if self._needs_impl_table(dep_graph.parsed.values()):
            self._shared_impl_table = self._fresh_temp()
            self._writeln(f"{self._shared_impl_table} = {{}}")
        self._module_names = resolve_module_names(
            (mod_name, dep_graph.parsed[mod_name])
            for mod_name in dep_graph.sorted_modules
        )

        # Compile each module in topological order
        for mod_name in dep_graph.sorted_modules:
            program = dep_graph.parsed[mod_name]
            names = self._module_names[mod_name]
            imported_members = self._open_module_scope(
                program, names, module_bindings, CompileError
            )

            self.output.write(
                f"\n\n# === Module: {module_display_name(mod_name)} ===\n"
            )
            self._display_module = None if mod_name == entrypoint else mod_name
            self._test_module = mod_name
            factory_name = f"_geno_module_{self._mangle_name(mod_name)}"
            self._writeln(f"def {factory_name}():")
            self._indent()

            for local_name, (imported_module, name) in sorted(imported_members.items()):
                member = self._module_member(module_bindings[imported_module], name)
                self._writeln(f"{self._mangle_name(local_name)} = {member}")

            self._compile_module_constants(program)
            self._collect_constructor_named_types(program, names.imports)

            # Compile definitions
            for defn in program.definitions:
                if isinstance(defn, TypeDef):
                    self._compile_type_def(defn)
                elif isinstance(defn, FunctionDef):
                    self._compile_function_def(defn)
                    if defn.name == self.entry_name and mod_name == entrypoint:
                        main_defn = defn
                elif isinstance(defn, ImplDef):
                    self._compile_impl_def(defn)
                # A TestBlock is compiled only in a test-harness build.
            self._register_test_blocks(program)
            self._emit_trait_dispatchers()
            self._emit_global_aliases()

            # Emit module namespace object for qualified access
            members = self._module_members(
                mod_name, module_bindings, is_entry=mod_name == entrypoint
            )
            attrs = ", ".join(f"{key!r}: {value}" for key, value in members.items())
            self._writeln(
                f"return _SimpleNamespace(**{{{attrs}}})"
                if attrs
                else "return _SimpleNamespace()"
            )
            self._dedent()
            self._writeln(f"{module_bindings[mod_name]} = {factory_name}()")
            if mod_name == entrypoint:
                # A host that imports the file finds the entry module's
                # definitions under the names a single-file build gives them.
                for name in members:
                    self._writeln(
                        f"{_exposed_python_name(name)} = "
                        f"{self._module_member(module_bindings[mod_name], name)}"
                    )
            self._active_module_bindings = {}
            self._imported_func_param_names = {}
            self._display_module = None

        if main_defn is not None:
            self._writeln(
                f"_geno_entry_main = get_field({module_bindings[entrypoint]}, "
                f"{self.entry_name!r})"
            )

        # Add main call
        if main_defn is not None and self.test_cases is None:
            self._trace_end_of_body()
            self.output.write(
                _compiled_main_guard(
                    is_async=is_async_execution_form(main_defn),
                    main_name="_geno_entry_main",
                    kind=classify_entrypoint_result(
                        dep_graph.parsed[entrypoint], dep_graph.parsed, self.entry_name
                    ),
                )
            )
        elif self.test_cases is not None:
            self._trace_end_of_body()

        return self._finish_trace(str(self.output.getvalue()), anchor_at)

    def _emit_source_location(self, location) -> None:
        """Emit a source mapping comment: # geno:<filename>:<line>."""
        if location and location.filename:
            filename = str(location.filename).encode("unicode_escape").decode("ascii")
            self._writeln(f"# geno:{filename}:{location.line}")

    def _module_member(self, module_object: str, name: str) -> str:
        return f"get_field({module_object}, {name!r})"

    # -- Syntax token hooks (BaseCompiler) ------------------------------------

    def _if_open(self, cond: str) -> str:
        return f"if {cond}:"

    def _else_open(self) -> str:
        return "else:"

    def _while_open(self, cond: str) -> str:
        return f"while {cond}:"

    def _for_open(self, var: str, iterable: str) -> str:
        return f"for {var} in {iterable}:"

    def _return_stmt(self, value: str) -> str:
        return f"return {value}"

    def _statement_terminator(self) -> str:
        return ""

    def _tuple_destructure_stmt(self, names_csv: str, value: str, mutable: bool) -> str:
        # Python has no ``let``/``const`` distinction at binding time —
        # tuple unpacking is the same for both ``let`` and ``var``.
        return f"({names_csv}) = {value}"

    def _emit_empty_block(self) -> None:
        self._writeln("pass")

    # =========================================================================
    # Type Definitions
    # =========================================================================

    def _compile_type_def(self, defn: TypeDef) -> None:
        """Compile a type definition to Python dataclasses."""
        self._writeln()
        self._emit_source_location(defn.location)
        self._writeln(f"# Type: {defn.name}")

        for variant in defn.variants:
            self._compile_variant(defn.name, defn.type_params, variant)
        scope = defn._json_constructor_scope or f".{defn.name}"
        if self._registers_json_constructors:
            for variant in defn.variants:
                self._writeln(
                    f"_GENO_JSON_CTORS[{(scope, variant.name)!r}] = "
                    f"{self._mangle_name(variant.name)}"
                )
        if self._shared_impl_table is not None:
            for variant in defn.variants:
                self._writeln(
                    f"{self._shared_impl_table}[{self._mangle_name(variant.name)}] = "
                    f"{scope!r}"
                )
        for variant in defn.variants:
            if not variant.field_defaults:
                continue
            field_types = dict(variant.fields)
            for field_name, default_expr in variant.field_defaults.items():
                helper = self._fresh_temp()
                with self._naming_scope(default_expr):
                    compiled_default = self._compile_expr(default_expr)
                compiled_default = self._bound_value(
                    compiled_default,
                    default_expr,
                    field_types[field_name],
                    owns=False,
                    mutable=True,
                )
                expected = getattr(
                    default_expr, "_expected_runtime_type", field_types[field_name]
                )
                compiled_default = self._promote_expr_to_expected_float(
                    compiled_default, expected, default_expr
                )
                self._writeln(f"def {helper}():")
                self._indent()
                self._writeln(f"return {compiled_default}")
                self._dedent()
                self._writeln(
                    f"_GENO_FIELD_DEFAULTS[{(scope, variant.name, field_name)!r}] = {helper}"
                )

        # Emit a Union type alias so the type name resolves in annotations
        variant_names = [v.name for v in defn.variants]
        emitted = [self._mangle_name(name) for name in variant_names]
        # A constructor of this or another type with the type's name (``type
        # Shape = Shape(n: Int) | Other``) already binds that name to its
        # class; an alias would replace it and make the constructor
        # uncallable (#128).  Annotations spell the Union out instead.
        if defn.name not in self._constructor_named_types:
            if len(variant_names) == 1:
                self._writeln(f"{self._mangle_name(defn.name)} = {emitted[0]}")
            else:
                self._writeln(
                    f"{self._mangle_name(defn.name)} = Union[{', '.join(emitted)}]"
                )
        self._writeln()

    def _collect_constructor_named_types(
        self, program: Program, imported_names: Collection[str] = ()
    ) -> None:
        types = [defn for defn in program.definitions if isinstance(defn, TypeDef)]
        bound = {variant.name for defn in types for variant in defn.variants}
        self._constructor_named_types = {
            defn.name: [variant.name for variant in defn.variants]
            for defn in types
            if (defn.name in bound or defn.name in imported_names)
            and [variant.name for variant in defn.variants] != [defn.name]
        }

    def _compile_variant(
        self, type_name: str, type_params: list[str], variant: TypeVariant
    ) -> None:
        """Compile a type variant to a Python dataclass with __slots__."""
        for index, (field_name, _field_type) in enumerate(variant.fields):
            # Python renames an attribute `__x` to `_Class__x`.
            if field_name in _PYTHON_KEYWORDS or field_name.startswith("__"):
                raise unrepresentable_field(
                    CompileError,
                    type_name,
                    variant,
                    index,
                    "cannot be represented safely by the Python backend",
                )

        # repr=False so Constructor.__repr__ (matching interpreter format) is used
        self._writeln("@dataclass(frozen=True, repr=False)")
        class_name = self._mangle_name(variant.name)
        self._writeln(f"class {class_name}(Constructor):")
        self._indent()

        # Emit __slots__ for memory efficiency
        if variant.fields:
            slot_names = ", ".join(f"'{f[0]}'" for f in variant.fields)
            self._writeln(f"__slots__ = ({slot_names},)")
            for field_name, field_type in variant.fields:
                py_type = self._compile_type_annotation(field_type)
                # Quote annotations to support recursive/self-referential ADTs.
                # @dataclass only reads field names from __annotations__, not types.
                self._writeln(f"{field_name}: '{py_type}'")
            if any(not _is_scalar_type(annot) for _name, annot in variant.fields):
                self._compile_nested_comparison(variant)
        else:
            self._writeln("__slots__ = ()")
            self._writeln("pass")

        self._dedent()
        if class_name != variant.name:
            # Renamed away from a host name (host_names.py); values still
            # print and match by their Geno name.
            self._writeln(f"_geno_named_constructor({class_name}, {variant.name!r})")
        self._writeln()

    def _compile_nested_comparison(self, variant: TypeVariant) -> None:
        """Emit the ``==`` and ``hash`` of a constructor that holds other values.

        They are what ``@dataclass`` generates, and go on without recursion
        where a long linked value meets the host's recursion limit.
        """

        def fields_of(target: str) -> list[str]:
            return [
                # The sandbox refuses an attribute that starts with ``_``.
                f"get_field({target}, {name!r})"
                if name.startswith("_")
                else f"{target}.{name}"
                for name, _annot in variant.fields
            ]

        mine, theirs = fields_of("self"), fields_of("other")
        equal = " and ".join(f"{a} == {b}" for a, b in zip(mine, theirs))
        for line in (
            "def __eq__(self, other):",
            "    if type(other) is not type(self):",
            "        return NotImplemented",
            "    try:",
            f"        return {equal}",
            "    except RecursionError:",
            "        return _geno_deep_equal(self, other)",
            "def __hash__(self):",
            "    try:",
            f"        return hash(({', '.join(mine)},))",
            "    except RecursionError:",
            "        return _geno_deep_hash(self)",
        ):
            self._writeln(line)

    def _compile_type_annotation(self, type_annot: TypeAnnotation) -> str:
        """Compile a type annotation to Python type hint."""
        if isinstance(type_annot, SimpleType):
            type_map = {
                "Int": "int",
                "Float": "float",
                "Bool": "bool",
                "String": "str",
                "Bytes": "_GenoBytes",
                "Unit": "None",
            }

            if type_annot.name in type_map and not type_annot.type_params:
                return type_map[type_annot.name]

            if type_annot.name == "List":
                if type_annot.type_params:
                    elem = self._compile_type_annotation(type_annot.type_params[0])
                    return f"list[{elem}]"
                return "list"

            if type_annot.name == "Array":
                return "_GenoArray"

            if type_annot.name == "Vec":
                return "_GenoVec"

            if type_annot.name == "Option":
                if type_annot.type_params:
                    val = self._compile_type_annotation(type_annot.type_params[0])
                    return f"Optional[{val}]"
                return "Optional"

            if type_annot.name == "Map":
                if len(type_annot.type_params) >= 2:
                    k = self._compile_type_annotation(type_annot.type_params[0])
                    v = self._compile_type_annotation(type_annot.type_params[1])
                    return f"dict[{k}, {v}]"
                return "dict"

            if type_annot.name == "Tuple":
                if type_annot.type_params:
                    params = ", ".join(
                        self._compile_type_annotation(p) for p in type_annot.type_params
                    )
                    return f"tuple[{params}]"
                return "tuple"

            if type_annot.name == "Result":
                if len(type_annot.type_params) >= 2:
                    ok = self._compile_type_annotation(type_annot.type_params[0])
                    err = self._compile_type_annotation(type_annot.type_params[1])
                    return f"Union[Ok[{ok}], Err[{err}]]"
                return "Union[Ok, Err]"

            same_name_variants = self._constructor_named_types.get(type_annot.name)
            if same_name_variants is not None:
                return f"Union[{', '.join(same_name_variants)}]"

            if type_annot.type_params:
                params = ", ".join(
                    self._compile_type_annotation(p) for p in type_annot.type_params
                )
                return f"{type_annot.name}[{params}]"

            return str(type_annot.name)

        elif isinstance(type_annot, FunctionType):
            params = ", ".join(
                self._compile_type_annotation(p) for p in type_annot.param_types
            )
            ret = self._compile_type_annotation(type_annot.return_type)
            return f"Callable[[{params}], {ret}]"

        return "Any"

    # =========================================================================
    # Function Definitions
    # =========================================================================

    # ``_compile_impl_def`` lives on ``BaseCompiler`` — shared loop plus
    # the ``_record_impl_def_location`` hook (which defaults to a no-op
    # for Python).  #622 slice 3.

    # ``_emit_trait_dispatchers`` lives on ``BaseCompiler`` — both
    # backends share the iterate-and-chain scaffolding.  This subclass
    # only provides the Python-specific emission hooks below (#622).

    def _emit_receiver_name(self) -> str:
        if self._shared_impl_table is None:
            return "type(self_arg).__name__"
        receiver = self._fresh_temp()
        self._writeln(
            f"{receiver} = {self._shared_impl_table}.get("
            "type(self_arg), type(self_arg).__name__)"
        )
        return receiver

    def _emit_shared_impl(self, key: str, mangled: str) -> None:
        self._writeln(f"{self._shared_impl_table}[{key!r}] = {mangled}")

    def _open_dispatcher(self, dispatcher: str) -> None:
        self._writeln(f"def {dispatcher}(self_arg, *_args):")

    def _emit_dispatcher_arm(
        self,
        receiver: str,
        *,
        is_first: bool,
        receivers: tuple[str, ...],
        mangled: str,
    ) -> None:
        cond = "if" if is_first else "elif"
        self._writeln(f"{cond} {receiver} in {receivers!r}:")
        self._indent()
        self._writeln(f"return {mangled}(self_arg, *_args)")
        self._dedent()

    def _emit_dispatcher_else(
        self, receiver: str, first_trait: str, method_name: str, *, has_arms: bool
    ) -> None:
        self._writeln("else:" if has_arms else "if True:")
        self._indent()
        if self._shared_impl_table is not None:
            impl = self._fresh_temp()
            self._writeln(
                f"{impl} = {self._shared_impl_table}.get("
                f"f'{first_trait}.{method_name}.{{{receiver}}}')"
            )
            self._writeln(f"if {impl} is not None:")
            self._indent()
            self._writeln(f"return {impl}(self_arg, *_args)")
            self._dedent()
        self._writeln(
            f"raise RuntimeError("
            f"f\"No implementation of trait '{first_trait}' "
            f'for type {{type(self_arg).__name__}}")'
        )
        self._dedent()

    def _close_dispatcher(self) -> None:
        # Python dispatcher body ends with a dedent — there's no
        # explicit closing punctuation.
        self._dedent()

    def _example_docstring(self, example: ExampleClause) -> str:
        """One example as a docstring line: ``<in> -> <out>`` or ``<in> panics``.

        A panics example's message is quoted with ``json.dumps``, which
        escapes every quote, so a message holding ``\"\"\"`` cannot end the
        docstring.
        """
        inputs = self._compile_expr(example.input_expr)
        if example.output_expr is not None:
            return f"{inputs} -> {self._compile_expr(example.output_expr)}"
        if example.panic_message is None:
            return f"{inputs} panics"
        return f"{inputs} panics {json.dumps(example.panic_message)}"

    def _compile_function_def(self, defn: FunctionDef) -> None:
        """Compile a function definition to Python.

        With a trace table, the function's host line range is recorded with
        its host and display names (proposal 0018, section 8).
        """
        trace = self._trace
        if trace is None:
            self._compile_function_def_untraced(defn)
            self._register_examples(defn, self._mangle_name(defn.name))
            return
        index = trace.function(
            self._mangle_name(defn.name), self._function_display_name(defn)
        )
        enclosing = trace.stack
        trace.stack = []
        self._write(trace.marker("D0", index))
        self._write(trace.marker("S", -1))
        try:
            self._compile_function_def_untraced(defn)
        finally:
            trace.stack = enclosing
            self._write(trace.marker("D1", index))
        self._register_examples(defn, self._mangle_name(defn.name))

    def _compile_function_def_untraced(self, defn: FunctionDef) -> None:
        with self._naming_scope(defn):
            self._compile_scoped_function_def(defn)

    def _compile_scoped_function_def(self, defn: FunctionDef) -> None:
        self._writeln()
        self._emit_source_location(defn.location)

        # Function signature with default values.
        # Annotations are quoted to support forward references to user-defined
        # types (recursive ADTs, types defined later in module order).
        param_parts = []
        for p in defn.params:
            ann = self._compile_type_annotation(p.param_type)
            part = f"{self._mangle_name(p.name)}: '{ann}'"
            if p.default_value is not None:
                part += " = _GENO_MISSING"
            param_parts.append(part)
        params = ", ".join(param_parts)
        ret_type = self._compile_type_annotation(defn.return_type)
        func_name = self._mangle_name(defn.name)
        async_prefix = "async " if is_async_execution_form(defn) else ""
        self._writeln(f"{async_prefix}def {func_name}({params}) -> '{ret_type}':")

        self._indent()
        if defn.is_extern:
            self._compile_extern_body(defn)
            self._dedent()
            return

        # Self tail calls run in constant stack (proposal 0022). An impl
        # method is called through its trait's dispatcher, never by its own
        # name, so only a top-level function has them.
        tail_plan = (
            plan_tail_calls(defn) if self._display_name_override is None else None
        )
        saved_tail = (
            self._tail_loop_calls,
            self._tail_trampoline_calls,
            self._tail_params,
            self._in_pure_leaf_function,
        )
        self._tail_loop_calls = {}
        self._tail_trampoline_calls = set()
        self._tail_params = defn.params
        self._in_pure_leaf_function = (
            id(defn) in self._copy_elision_plan.pure_leaf_functions
        )
        try:
            self._compile_function_interior(defn, tail_plan)
        finally:
            (
                self._tail_loop_calls,
                self._tail_trampoline_calls,
                self._tail_params,
                self._in_pure_leaf_function,
            ) = saved_tail
        self._dedent()

    def _compile_extern_body(self, defn: FunctionDef) -> None:
        """An extern's body: the runtime checks ``ffi`` and calls the host.

        The binding is passed already split, so the runtime imports the module
        it names only when the call is allowed (proposal 0025).
        """
        if defn._extern_shapes is None:
            raise CompileError(f"Extern function '{defn.name}' was not type-checked")
        codec = defn._extern_shapes
        spec = (defn.extern_bindings or {}).get("python")
        binding = None if spec is None else python_binding(spec)
        arguments = _python_tuple(self._mangle_name(p.name) for p in defn.params)
        types_arg = tuple(codec.types.items())
        # Located at the declaration, as the interpreter locates the call.
        with self._traced_statement(defn.location):
            if defn.is_async:
                self._writeln(
                    f"return await _geno_extern_call_async({defn.name!r}, {binding!r}, "
                    f"{arguments}, {codec.params!r}, {codec.result!r}, {types_arg!r})"
                )
            else:
                self._writeln(
                    f"return _geno_extern_call({defn.name!r}, {binding!r}, "
                    f"{arguments}, {codec.params!r}, {codec.result!r}, {types_arg!r})"
                )

    def _compile_function_interior(
        self, defn: FunctionDef, tail_plan: TailCallPlan | None
    ) -> None:
        """Emit everything of *defn* below its `def` line."""
        # Docstring with specs
        if defn.specs.requires or defn.specs.ensures or defn.specs.examples:
            self._writeln('"""')
            with self._naming_scope():  # text: names stay as they are written
                for req in defn.specs.requires:
                    self._writeln(f"Requires: {self._compile_expr(req.condition)}")
                for ens in defn.specs.ensures:
                    self._writeln(f"Ensures: {self._compile_expr(ens.condition)}")
                for ex in defn.specs.examples:
                    self._writeln(f"Example: {self._example_docstring(ex)}")
            self._writeln('"""')

        step = ""
        waiting = ""
        if tail_plan is not None and tail_plan.form == "loop":
            # Nothing can observe that the parameters are reused: the body
            # is a loop, and a tail call assigns them and continues it.
            self._tail_loop_calls = {id(call): call for call in tail_plan.calls}
            self._writeln("while True:")
            self._indent()
        elif tail_plan is not None:
            # Each logical call is one call of this inner function, with its
            # own bindings; the loop below it runs them one after another.
            self._tail_trampoline_calls = tail_plan.trampoline_expressions()
            step = self._fresh_temp()
            step_params = ", ".join(
                self._mangle_name(p.name)
                + (" = _GENO_MISSING" if p.default_value is not None else "")
                for p in defn.params
            )
            self._writeln(f"def {step}({step_params}):")
            self._indent()

        for p in defn.params:
            if p.default_value is None:
                continue
            with self._traced_statement(p.default_value.location):
                param_name = self._mangle_name(p.name)
                default_value = self._compile_call_argument(p.default_value)
                self._writeln(f"if {param_name} is _GENO_MISSING:")
                self._indent()
                self._writeln(f"{param_name} = {default_value}")
                self._dedent()

        # Contract failures name the function, its parameters and the call's
        # argument values (proposal 0018); the values are rendered only once
        # a clause has failed.
        display_name = self._function_display_name(defn)
        param_names = tuple(p.name for p in defn.params)
        param_values = _python_tuple(self._mangle_name(p.name) for p in defn.params)

        # If we have ensures clauses, we need to wrap the body
        has_ensures = any(
            not isinstance(ens.condition, BooleanLiteral) or not ens.condition.value
            for ens in defn.specs.ensures
        )
        # A top-level `let n = ...` rebinds parameter `n` itself (the body
        # helper declares the parameters nonlocal), and the ensures clauses
        # see the rebound value by design. Only such a function keeps the
        # call's arguments, so its failure still reports the call; any other
        # function renders its parameters at failure time and pays nothing.
        call_arguments = param_values
        if has_ensures and self._direct_binding_names(defn.body) & set(param_names):
            call_arguments = self._fresh_temp()
            self._writeln(f"{call_arguments} = {param_values}")

        # Generate requires checks at function entry
        for index, req in enumerate(defn.specs.requires):
            if isinstance(req.condition, BooleanLiteral):
                if req.condition.value:
                    continue
                raise CompileError(
                    f"`requires false` on {defn.name} makes the function uncallable"
                )
            # The check's lines are a statement located at the clause, so a
            # failure maps to the clause (proposal 0018, section 8).
            with self._traced_statement(req.condition.location):
                self._compile_requires_check(
                    defn, req, index, display_name, param_names, param_values
                )

        body_helper = self._fresh_temp() if has_ensures else ""

        if has_ensures:
            # Use a helper function to capture result and check ensures.
            # When the enclosing function is async the helper must also be
            # async — otherwise an `await` inside the body compiles to
            # invalid Python (issue #666).
            helper_prefix = "async " if is_async_execution_form(defn) else ""
            self._writeln(f"{helper_prefix}def {body_helper}():")
            self._indent()
            if defn.params:
                # The helper implements the same invocation frame. Rebinding
                # a parameter must update the value observed by postconditions.
                names = ", ".join(self._mangle_name(p.name) for p in defn.params)
                self._writeln(f"nonlocal {names}")

        # Only wrap in try/except for ? operator propagation when the
        # function actually uses the ? operator. This avoids exception-
        # setup overhead in hot loops for leaf functions.
        uses_propagate = self._uses_propagate(defn)

        if uses_propagate:
            self._writeln("try:")
            self._indent()

        if not defn.body:
            self._writeln("pass")
        else:
            with self._function_scope(
                (p.name for p in defn.params),
                defn.body,
                nonlocal_params=(p.name for p in defn.params) if has_ensures else (),
            ):
                for stmt in defn.body:
                    self._compile_statement(stmt)

        if uses_propagate:
            self._dedent()
            self._writeln("except _PropagateReturn as __geno_pr__:")
            self._indent()
            self._writeln("return __geno_pr__.value")
            self._dedent()

        if has_ensures:
            self._dedent()
            # Call the body and capture result. For async enclosing
            # functions the helper is async too, so the call must be awaited.
            call_prefix = "await " if is_async_execution_form(defn) else ""
            result_name = self._fresh_temp()
            self._writeln(f"{result_name} = {call_prefix}{body_helper}()")
            check = ""
            if tail_plan is not None and tail_plan.snapshots:
                # Each logical call has its own check (TailCallPlan.snapshots):
                # a call that ends in a tail call is checked later, with the
                # result.
                check = self._fresh_temp()
                self._writeln(f"def {check}({result_name}):")
                self._indent()
            elif tail_plan is not None:
                # Every call's check would compute the same thing: the last
                # call's check stands for those a tail call replaced.
                self._writeln(f"if isinstance({result_name}, _GenoTailCall):")
                self._indent()
                self._writeln(f"return {result_name}")
                self._dedent()
            if not check and self._expected_runtime_type_is_float(defn.return_type):
                self._writeln(f"{result_name} = _promote_int_to_float({result_name})")
            # Check ensures clauses
            for index, ens in enumerate(defn.specs.ensures):
                if isinstance(ens.condition, BooleanLiteral):
                    if ens.condition.value:
                        continue
                    raise CompileError(
                        f"`ensures false` on {defn.name} makes the function unusable"
                    )
                with self._traced_statement(ens.condition.location):
                    self._compile_ensures_check(
                        defn,
                        ens,
                        index,
                        result_name,
                        (display_name, ens.source_text, param_names, call_arguments),
                        param_values if call_arguments != param_values else None,
                    )
            if check:
                self._writeln("return None")
                self._dedent()
                self._writeln(f"if isinstance({result_name}, _GenoTailCall):")
                self._indent()
                self._writeln(f"{result_name}.ensures = {check}")
                self._writeln(f"return {result_name}")
                self._dedent()
                if self._expected_runtime_type_is_float(defn.return_type):
                    self._writeln(
                        f"{result_name} = _promote_int_to_float({result_name})"
                    )
                self._writeln(f"{check}({result_name})")
            self._writeln(f"return {result_name}")

        if tail_plan is not None and tail_plan.form == "loop":
            if not isinstance(defn.body[-1], ReturnStatement) and (
                id(getattr(defn.body[-1], "expression", None))
                not in self._tail_loop_calls
            ):
                # A body that ends without a tail call ends the function.
                self._writeln("return None")
            self._dedent()
        elif tail_plan is not None:
            self._dedent()
            outcome = self._fresh_temp()
            arguments = ", ".join(self._mangle_name(p.name) for p in defn.params)
            if tail_plan.snapshots:
                waiting = self._fresh_temp()
                self._writeln(f"{waiting} = []")
            self._writeln(f"{outcome} = {step}({arguments})")
            self._writeln(f"while isinstance({outcome}, _GenoTailCall):")
            self._indent()
            if waiting:
                self._writeln(f"{waiting}.append({outcome}.ensures)")
            self._writeln(f"{outcome} = {step}(*{outcome}.arguments)")
            self._dedent()
            if waiting:
                # Every replaced call returns this result: innermost first.
                self._writeln(f"while {waiting}:")
                self._indent()
                self._writeln(f"{waiting}.pop()({outcome})")
                self._dedent()
            self._writeln(f"return {outcome}")

    def _tail_call_values(self, call: FunctionCall) -> tuple[list[str], list[str]]:
        """A self tail call's arguments: statements-free bindings and values.

        Returns ``(bindings, values)``. ``values`` are the expressions for the
        parameters in order, ``_GENO_MISSING`` for one the call leaves to its
        default. When named arguments are written out of parameter order,
        ``bindings`` are ``name = value`` pairs in source order, which
        ``values`` then name, so evaluation order is the written order.
        """
        names = [p.name for p in self._tail_params]
        if any(arg.name for arg in call.arguments):
            ordered = self._reorder_call_args_for_compile(call.arguments, names)
        else:
            ordered = list(call.arguments)
        ordered += [None] * (len(names) - len(ordered))
        concrete = [arg for arg in ordered if arg is not None]
        in_order = all(a is b for a, b in zip(call.arguments, concrete))
        compiled = {
            id(arg): self._compile_call_argument(arg.value) for arg in call.arguments
        }
        bindings: list[str] = []
        if not in_order:
            for arg in call.arguments:
                temporary = self._fresh_temp()
                bindings.append(f"{temporary} = {compiled[id(arg)]}")
                compiled[id(arg)] = temporary
        values = [
            "_GENO_MISSING" if arg is None else compiled[id(arg)] for arg in ordered
        ]
        return bindings, values

    def _compile_tail_loop_call(self, call: FunctionCall) -> None:
        """Assign the parameters for the next logical call and start it."""
        bindings, values = self._tail_call_values(call)
        for binding in bindings:
            self._writeln(binding)
        if values:
            targets = ", ".join(self._mangle_name(p.name) for p in self._tail_params)
            self._writeln(f"{targets} = {', '.join(values)}")
        self._writeln("continue")

    def _compile_tail_trampoline_call(self, call: FunctionCall) -> str:
        """The `_GenoTailCall` that asks the trampoline for the next call."""
        bindings, values = self._tail_call_values(call)
        while values and values[-1] == "_GENO_MISSING":
            values.pop()
        request = f"_GenoTailCall({', '.join(values)})"
        if not bindings:
            return request
        names = ", ".join(binding.split(" = ", 1)[0] for binding in bindings)
        sources = ", ".join(binding.split(" = ", 1)[1] for binding in bindings)
        return f"(lambda {names}: {request})({sources})"

    # -- Test-harness builds (proposal 0024) ---------------------------------

    def _register_test_blocks(self, program: Program) -> None:
        if self.test_cases is None:
            return
        blocks = [d for d in program.definitions if isinstance(d, TestBlock)]
        for ordinal, block in enumerate(blocks):
            self._register_test_block(block, ordinal)

    def _emit_example_case(
        self, defn: FunctionDef, example: ExampleClause, function_ref: str
    ) -> None:
        """Register one example: its arguments, its function, its expectation.

        The arguments and the expected value are thunks, so each is evaluated
        when the example runs and a failure in one is that example's alone.
        An Int written for a Float parameter or result is widened here, as a
        call site and a `return` widen it.
        """
        if self._example_spreads(defn, example):
            # The tuple the expression yields is the argument list.
            inputs = self._compile_stored_value(example.input_expr)
            arguments_thunk = f"lambda: tuple({inputs})"
        else:
            arguments = self._example_arguments(defn, example)
            parts = []
            for param, argument in zip(defn.params, arguments):
                parts.append(
                    self._promote_expr_to_expected_float(
                        self._compile_expr(argument),
                        param._resolved_type or param.param_type,
                        argument,
                    )
                )
            values = "".join(f"{part}, " for part in parts)
            arguments_thunk = f"lambda: ({values})"
        expected = "None"
        if example.output_expr is not None:
            expected = "lambda: " + self._promote_expr_to_expected_float(
                self._compile_expr(example.output_expr),
                defn.return_type,
                example.output_expr,
            )
        self._writeln(
            f"{TEST_REGISTRY_NAME}.append((({arguments_thunk}), "
            f"{function_ref}, {expected}))"
        )

    def _emit_test_block_case(self, function_ref: str) -> None:
        self._writeln(f"{TEST_REGISTRY_NAME}.append((None, {function_ref}, None))")

    def _compile_requires_check(
        self,
        defn: FunctionDef,
        req: RequiresClause,
        index: int,
        display_name: str,
        param_names: tuple[str, ...],
        param_values: str,
    ) -> None:
        """Emit the check of one ``requires`` clause at function entry."""
        with self._with_name_overrides(
            {p.name: self._mangle_name(p.name) for p in defn.params}
        ):
            cond = self._compile_expr(req.condition)
        described = (display_name, req.source_text, param_names, param_values)
        cond = self._contract_condition(
            req.condition,
            cond,
            self._contract_violation_call("requires", "propagate", index, *described),
        )
        self._writeln(f"if not ({cond}):")
        self._indent()
        self._writeln(
            "raise "
            + self._contract_violation_call("requires", "false", index, *described)
        )
        self._dedent()

    def _compile_ensures_check(
        self,
        defn: FunctionDef,
        ens: EnsuresClause,
        index: int,
        result_name: str,
        described: tuple[str, str | None, tuple[str, ...], str],
        checked: str | None,
    ) -> None:
        """Emit the check of one ``ensures`` clause after the body ran."""
        # The implicit result binding belongs only to the contract;
        # the body can still read a module constant named result.
        contract_bindings = {p.name: self._mangle_name(p.name) for p in defn.params}
        contract_bindings["result"] = result_name
        with self._with_name_overrides(contract_bindings):
            cond = self._compile_expr(ens.condition)
        cond = self._contract_condition(
            ens.condition,
            cond,
            self._contract_violation_call(
                "ensures",
                "propagate",
                index,
                *described,
                result=result_name,
                checked=checked,
            ),
        )
        self._writeln(f"if not ({cond}):")
        self._indent()
        self._writeln(
            "raise "
            + self._contract_violation_call(
                "ensures",
                "false",
                index,
                *described,
                result=result_name,
                checked=checked,
            )
        )
        self._dedent()

    def _contract_condition(
        self, condition: Expression, compiled: str, violation: str
    ) -> str:
        """Evaluate a contract clause that uses ``?``; return what to test.

        A ``?`` that propagates inside a ``requires`` or ``ensures`` clause
        would otherwise escape the function as ``_PropagateReturn``; like the
        interpreter, it is a contract violation (*violation*, the expression
        that builds it). A clause without a ``?`` of its own is tested as
        compiled.
        """
        if not self._contains_propagate(condition):
            return compiled
        value = self._fresh_temp()
        self._writeln("try:")
        self._indent()
        self._writeln(f"{value} = {compiled}")
        self._dedent()
        self._writeln("except _PropagateReturn:")
        self._indent()
        self._writeln(f"raise {violation} from None")
        self._dedent()
        return value

    @staticmethod
    def _contract_violation_call(
        clause: str,
        reason: str,
        index: int,
        function: str,
        clause_text: str | None,
        names: tuple[str, ...],
        values: str,
        *,
        result: str | None = None,
        checked: str | None = None,
    ) -> str:
        """The prelude call that builds a contract violation (proposal 0018).

        Every text is an escaped Python literal (``repr``), never f-string
        text, so a clause containing braces, quotes or backslashes is safe.
        The call returns the exception; the ``raise`` stays in the Geno
        function's own frame.
        """
        parts = [
            repr(clause),
            repr(reason),
            str(index),
            repr(function),
            repr(clause_text),
            repr(names),
            values,
        ]
        if result is not None:
            parts.append(result)
        if checked is not None:
            parts.append(f"checked={checked}")
        return f"_geno_contract_violation({', '.join(parts)})"

    # =========================================================================
    # Statements
    # =========================================================================

    def _compile_statement(self, stmt: Statement) -> None:
        """Compile a statement to Python.

        With a trace table (proposal 0018), every statement kind is recorded,
        so a runtime failure maps back to the statement that raised it.
        """
        if self._trace is None:
            self._compile_statement_untraced(stmt)
            return
        with self._traced_statement(stmt.location):
            self._compile_statement_untraced(stmt)

    def _compile_statement_untraced(self, stmt: Statement) -> None:
        stmt_type = type(stmt)

        if self._tail_loop_calls:
            value: Expression | None = None
            if isinstance(stmt, ReturnStatement):
                value = stmt.value
            elif isinstance(stmt, ExpressionStatement):
                value = stmt.expression
            tail_call = self._tail_loop_calls.get(id(value))
            if tail_call is not None:
                self._emit_source_location(stmt.location)
                self._compile_tail_loop_call(tail_call)
                return
        elif (
            self._tail_trampoline_calls
            and isinstance(stmt, ExpressionStatement)
            and id(stmt.expression) in self._tail_trampoline_calls
        ):
            # The call a `Unit` function ends with: hand it to the trampoline.
            self._writeln(f"return {self._compile_expr(stmt.expression)}")
            return

        # Emit source mapping comment for control-flow and binding statements
        if stmt_type in (
            LetStatement,
            VarStatement,
            IfStatement,
            WhileStatement,
            ForStatement,
            MatchStatement,
            ReturnStatement,
        ) or isinstance(
            stmt,
            (
                LetStatement,
                VarStatement,
                IfStatement,
                WhileStatement,
                ForStatement,
                MatchStatement,
                ReturnStatement,
            ),
        ):
            self._emit_source_location(stmt.location)

        if stmt_type is LetStatement:
            self._compile_let_statement(cast(LetStatement, stmt))
        elif stmt_type is VarStatement:
            self._compile_var_statement(cast(VarStatement, stmt))
        elif stmt_type is TupleDestructureStatement:
            self._compile_tuple_destructure(cast(TupleDestructureStatement, stmt))
        elif stmt_type is PatternDestructureStatement:
            self._compile_pattern_destructure(cast(PatternDestructureStatement, stmt))
        elif stmt_type is AssignStatement:
            self._compile_assign_statement(cast(AssignStatement, stmt))
        elif stmt_type is IndexAssignStatement:
            self._compile_index_assign_statement(cast(IndexAssignStatement, stmt))
        elif stmt_type is FieldAssignStatement:
            self._compile_field_assign_statement(cast(FieldAssignStatement, stmt))
        elif stmt_type is IfStatement:
            self._compile_if_statement(cast(IfStatement, stmt))
        elif stmt_type is WhileStatement:
            self._compile_while_statement(cast(WhileStatement, stmt))
        elif stmt_type is ForStatement:
            self._compile_for_statement(cast(ForStatement, stmt))
        elif stmt_type is MatchStatement:
            self._compile_match_statement(cast(MatchStatement, stmt))
        elif stmt_type is ReturnStatement:
            self._compile_return_statement(cast(ReturnStatement, stmt))
        elif stmt_type is BreakStatement:
            self._writeln("break")
        elif stmt_type is ContinueStatement:
            self._writeln("continue")
        elif stmt_type is ExpressionStatement:
            expr_stmt = cast(ExpressionStatement, stmt)
            self._writeln(self._compile_expr(expr_stmt.expression))
        else:
            self._compile_statement_slowpath(stmt)

    def _compile_statement_slowpath(self, stmt: Statement) -> None:
        """Compatibility fallback for statement subclasses."""
        if isinstance(stmt, LetStatement):
            self._compile_let_statement(stmt)
        elif isinstance(stmt, VarStatement):
            self._compile_var_statement(stmt)
        elif isinstance(stmt, TupleDestructureStatement):
            self._compile_tuple_destructure(stmt)
        elif isinstance(stmt, PatternDestructureStatement):
            self._compile_pattern_destructure(stmt)
        elif isinstance(stmt, AssignStatement):
            self._compile_assign_statement(stmt)
        elif isinstance(stmt, IndexAssignStatement):
            self._compile_index_assign_statement(stmt)
        elif isinstance(stmt, FieldAssignStatement):
            self._compile_field_assign_statement(stmt)
        elif isinstance(stmt, IfStatement):
            self._compile_if_statement(stmt)
        elif isinstance(stmt, WhileStatement):
            self._compile_while_statement(stmt)
        elif isinstance(stmt, ForStatement):
            self._compile_for_statement(stmt)
        elif isinstance(stmt, MatchStatement):
            self._compile_match_statement(stmt)
        elif isinstance(stmt, ReturnStatement):
            self._compile_return_statement(stmt)
        elif isinstance(stmt, BreakStatement):
            self._writeln("break")
        elif isinstance(stmt, ContinueStatement):
            self._writeln("continue")
        elif isinstance(stmt, ExpressionStatement):
            self._writeln(self._compile_expr(stmt.expression))
        elif isinstance(stmt, AssertStatement):
            self._compile_assert_statement(stmt)
        else:
            raise CompileError(f"Unsupported statement node: {type(stmt).__name__}")

    def _compile_assert_statement(self, stmt: AssertStatement) -> None:
        """Compile an assert; only the test harness builds `test` blocks."""
        comparison, negated = stmt.comparison()
        arguments = [repr(stmt.source_text), str(ASSERT_OPERAND_LIMIT)]
        if comparison is None:
            holds = self._compile_expr(stmt.expression)
        else:
            check, sides = self._hold_operands(comparison)
            for name, side in sides:
                self._writeln(f"{name} = {self._compile_expr(side)}")
            names = [name for name, _side in sides]
            arguments += names
            with self._with_name_overrides(dict(zip(names, names))):
                holds = self._compile_expr(check)
        self._writeln(f"if {holds}:" if negated else f"if not ({holds}):")
        self._indent()
        self._writeln(f"raise _geno_assertion_error({', '.join(arguments)})")
        self._dedent()

    def _compile_field_assign_statement(self, stmt: FieldAssignStatement) -> None:
        """Compile field assignment against frozen Python constructor dataclasses."""
        value = None
        if stmt._value_first:
            self._hold_path_indices(stmt)
            value = self._hold_value(self._compile_written_value(stmt))
        path: list[FieldAccess | IndexAccess] = []
        root = stmt.target
        while isinstance(root, (FieldAccess, IndexAccess)):
            path.append(root)
            root = root.target
        if any(
            isinstance(getattr(node, "_resolved_type", None), TupleType)
            for node in (root, *path)
        ):
            # A Python tuple cannot be written in place, so the path is owned
            # one step at a time, each before the next index is evaluated:
            # only the element the write goes through is copied, and each
            # tuple is rebuilt around it; a tuple root is rebound to its
            # rebuilt tuple, as the interpreter does (#129).
            trail = self._fresh_temp()
            root_value = self._compile_expr(root)
            rebind = isinstance(root, Identifier) and isinstance(
                getattr(root, "_resolved_type", None), TupleType
            )
            self._writeln(f"{trail} = [[{root_value}, None, None]]")
            for node in reversed(path):
                if isinstance(node, IndexAccess):
                    step = f"True, {self._compile_index(node)}"
                else:
                    step = f"False, {node.field_name!r}"
                call = f"_geno_own_step({trail}, {step})"
                self._writeln(f"{root_value} = {call}" if rebind else call)
            target = f"{trail}[-1][0]"
        else:
            target = self._compile_write_target(stmt.target)
        if value is None:
            value = self._compile_written_value(stmt)
        self._writeln(f"_object_setattr({target}, {stmt.field_name!r}, {value})")

    def _compile_written_value(self, stmt: FieldAssignStatement) -> str:
        return self._snapshot_value(self._compile_stored_value(stmt.value), stmt.value)

    def _write_growth(
        self,
        operation: str,
        name: str,
        added: list[str],
        location: SourceLocation | None,
    ) -> None:
        if operation == "insert":
            key, value = added
            self._trace_candidate("_check_collection_kind", location)
            self._writeln(
                f"if len({name}) >= _MAX_COLLECTION_SIZE and {key} not in {name}: "
                f'_check_collection_kind("Map", len({name}) + 1)'
            )
            self._writeln(f"{name}[{key}] = {value}")
            return
        size = f"len({name}) + " + (
            "1" if operation == "append" else f"len({added[0]})"
        )
        self._trace_candidate("_list_size_exceeded", location)
        self._writeln(f"if {size} > _MAX_COLLECTION_SIZE: _list_size_exceeded({size})")
        self._writeln(f"{name}.{operation}({added[0]})")

    def _hold_value(self, value: str) -> str:
        temporary = self._fresh_temp()
        self._writeln(f"{temporary} = {value}")
        return temporary

    def _compile_write_target(self, expr: Expression) -> str:
        """Compile the value a field write lands in, unsharing its path (#129)."""
        if isinstance(expr, FieldAccess):
            parent = self._compile_write_target(expr.target)
            return f"_geno_own_field({parent}, {expr.field_name!r})"
        if isinstance(expr, IndexAccess):
            parent = self._compile_write_target(expr.target)
            index = self._compile_index(expr)
            return f"_geno_own_index({parent}, {index})"
        return self._compile_expr(expr)

    def _open_else_if(self, stmt: IfStatement) -> bool:
        """Compile an `else if` to `elif`: Python limits levels of indentation."""
        with (
            self._block_scope(statements=[stmt]),
            self._traced_statement(stmt.location),
        ):
            outer_output = self.output
            self.output = StringIO()
            self._indent()
            try:
                cond = self._compile_expr(stmt.condition)
                definitions = self.output.getvalue()
            finally:
                self._dedent()
                self.output = outer_output
            if definitions:
                # The condition's lambdas are defined where it is evaluated.
                self._writeln(self._else_open())
                self._indent()
                self._emit_source_location(stmt.location)
                self._write(definitions)
                self._writeln(self._if_open(cond))
                self._compile_if_branches(stmt)
                self._dedent()
                return False
            self._emit_source_location(stmt.location)
            self._writeln(f"el{self._if_open(cond)}")
            return True

    def _compile_while_statement(self, stmt: WhileStatement) -> None:
        self._loop_capture_names.append(self._loop_lambda_names(stmt.body))
        try:
            super()._compile_while_statement(stmt)
        finally:
            self._loop_capture_names.pop()

    def _compile_for_statement(self, stmt: ForStatement) -> None:
        """Compile for loops while preserving per-iteration lambda captures."""
        iterable = self._compile_expr(stmt.iterable)
        if not isinstance(stmt.iterable, ListLiteral):
            # A literal promotes its own elements.
            iterable = self._promote_expr_to_expected_float(
                iterable,
                getattr(stmt.iterable, "_expected_runtime_type", None),
                stmt.iterable,
            )
        self._loop_capture_names.append(self._loop_lambda_names(stmt.body))
        try:
            with self._block_scope():
                # Bind inside the body so a captured induction variable also
                # receives a fresh cell on every iteration.
                captured = any(
                    stmt.variable in names for names in self._loop_capture_names
                )
                iteration_value = (
                    self._fresh_temp()
                    if captured
                    else self._declare_block_binding(stmt.variable)
                )
                self._writeln(self._for_open(iteration_value, iterable))
                self._indent()
                if captured:
                    var = self._declare_block_binding(stmt.variable)
                    self._writeln(f"{var} = {iteration_value}")
                self._initialize_module_constant_shadows(stmt.body)
                for statement in stmt.body:
                    self._compile_statement(statement)
                if not stmt.body and not captured:
                    self._emit_empty_block()
                self._dedent()
                self._emit_block_close()
        finally:
            self._loop_capture_names.pop()

    def _compile_module_constants(self, program: Program) -> None:
        """Emit module-level constants ahead of every other definition."""
        self._module_constant_names = {
            defn.name
            for defn in program.definitions
            if isinstance(defn, ModuleConstant)
        }
        for defn in program.definitions:
            if not isinstance(defn, ModuleConstant):
                continue
            # Constants have their own identity so a host language's local
            # declaration hoisting cannot capture earlier lexical references.
            name = self._mangle_name(defn.name)
            identity = self._fresh_temp()
            with self._naming_scope(defn.value):
                rhs = self._promote_expr_to_expected_float(
                    self._compile_expr(defn.value),
                    getattr(defn, "_expected_runtime_type", defn.type_annotation),
                    defn.value,
                )
            # Only builtins, which exist already: define them before use.
            self._emit_global_aliases()
            self._active_module_bindings[defn.name] = identity
            if defn.type_annotation is not None:
                ann = self._compile_type_annotation(defn.type_annotation)
                self._writeln(f"{name}: '{ann}' = {rhs}")
            else:
                self._writeln(f"{name} = {rhs}")
            self._writeln(f"{identity} = {name}")

    def _compile_let_statement(self, stmt: LetStatement) -> None:
        """Compile a let statement.

        Snapshot value containers while preserving explicit mutable references.
        """
        type_annot = stmt.type_annotation
        # Determine copy strategy from the declared type
        type_name = (
            getattr(type_annot, "name", None)
            if isinstance(type_annot, SimpleType)
            else None
        )
        expected_let_type = getattr(stmt, "_expected_runtime_type", type_annot)
        if type_name not in (
            "List",
            "Map",
        ) and not self._expected_runtime_type_is_float(expected_let_type):
            stmt_form = self._try_stmt_form_int_rhs(stmt.value)
            if stmt_form is not None:
                raw, needs_check = stmt_form
                name = self._declare_block_binding(stmt.name)
                if type_annot is not None and name not in self._nonlocal_param_names:
                    ann = self._compile_type_annotation(type_annot)
                    self._writeln(f"{name}: '{ann}' = {raw}")
                else:
                    self._writeln(f"{name} = {raw}")
                if needs_check:
                    self._writeln_int_bits_check(name)
                return
        value = self._compile_expr(stmt.value)
        name = self._declare_block_binding(stmt.name)
        expected_runtime = getattr(stmt, "_expected_runtime_type", type_annot)
        rhs = self._bound_value(
            value, stmt.value, expected_runtime, owns=stmt._owns_value, mutable=False
        )
        rhs = self._promote_expr_to_expected_float(rhs, expected_runtime, stmt.value)
        if type_annot is not None and name not in self._nonlocal_param_names:
            ann = self._compile_type_annotation(type_annot)
            # Quote annotations to match function signatures and ADT fields,
            # preventing forward-reference issues with user-defined types.
            self._writeln(f"{name}: '{ann}' = {rhs}")
        else:
            self._writeln(f"{name} = {rhs}")

    def _compile_var_statement(self, stmt: VarStatement) -> None:
        """Compile a var statement.

        Copy semantics must match let — var only makes the binding mutable,
        not the value.  Array is a reference type and is never copied.
        """
        type_annot = stmt.type_annotation
        type_name = (
            getattr(type_annot, "name", None)
            if isinstance(type_annot, SimpleType)
            else None
        )
        expected_type = getattr(stmt, "_expected_runtime_type", type_annot)
        if type_name not in (
            "List",
            "Map",
        ) and not self._expected_runtime_type_is_float(expected_type):
            stmt_form = self._try_stmt_form_int_rhs(stmt.value)
            if stmt_form is not None:
                raw, needs_check = stmt_form
                name = self._declare_block_binding(stmt.name)
                if type_annot is not None and name not in self._nonlocal_param_names:
                    ann = self._compile_type_annotation(type_annot)
                    self._writeln(f"{name}: '{ann}' = {raw}")
                else:
                    self._writeln(f"{name} = {raw}")
                if needs_check:
                    self._writeln_int_bits_check(name)
                return
        value = self._compile_expr(stmt.value)
        name = self._declare_block_binding(stmt.name)
        rhs = self._bound_value(
            value, stmt.value, expected_type, owns=stmt._owns_value, mutable=True
        )
        rhs = self._promote_expr_to_expected_float(rhs, expected_type, stmt.value)
        if type_annot is not None and name not in self._nonlocal_param_names:
            ann = self._compile_type_annotation(type_annot)
            # Quote annotations to match function signatures and ADT fields,
            # preventing forward-reference issues with user-defined types.
            self._writeln(f"{name}: '{ann}' = {rhs}")
        else:
            self._writeln(f"{name} = {rhs}")

    def _compile_tuple_destructure(self, stmt: TupleDestructureStatement) -> None:
        value = self._promote_expr_to_expected_float(
            self._compile_expr(stmt.value),
            getattr(stmt.value, "_expected_runtime_type", None),
            stmt.value,
        )
        temporary = self._fresh_temp()
        self._writeln(f"{temporary} = {value}")
        base_needs_copy = self._needs_deep_copy(
            stmt.value, stmt.type_annotation, mutable_binding=stmt.mutable
        )
        resolved = getattr(stmt.value, "_resolved_type", None)
        elem_types = resolved.element_types if isinstance(resolved, TupleType) else ()
        for index, name in enumerate(stmt.names):
            target = self._declare_block_binding(name)
            elem_needs_copy = base_needs_copy and (
                index >= len(elem_types)
                or self._copy_elision_plan.type_may_reach_mutation(elem_types[index])
            )
            rhs = self._bound_part(
                f"{temporary}[{index}]", elem_needs_copy, name in stmt._owning_names
            )
            self._writeln(f"{target} = {rhs}")

    def _compile_pattern_destructure(self, stmt: PatternDestructureStatement) -> None:
        value = self._promote_expr_to_expected_float(
            self._compile_expr(stmt.value),
            getattr(stmt.value, "_expected_runtime_type", None),
            stmt.value,
        )
        temporary = self._fresh_temp()
        self._writeln(f"{temporary} = {value}")
        base_needs_copy = self._needs_deep_copy(
            stmt.value, stmt.type_annotation, mutable_binding=stmt.mutable
        )
        scrutinee_type = getattr(stmt.value, "_resolved_type", stmt.type_annotation)
        for (
            name,
            access_expr,
            type_hint,
        ) in self._pattern_destructure_bindings_with_types(
            stmt.pattern, temporary, scrutinee_type
        ):
            target = self._declare_block_binding(name)
            field_needs_copy = base_needs_copy and (
                type_hint is None
                or self._copy_elision_plan.annotation_may_reach_mutation(type_hint)
            )
            rhs = self._bound_part(
                access_expr, field_needs_copy, name in stmt._owning_names
            )
            self._writeln(f"{target} = {rhs}")

    def _compile_return_statement(self, stmt: ReturnStatement) -> None:
        value = self._compile_expr(stmt.value)
        value = self._promote_expr_to_expected_float(
            value, getattr(stmt, "_expected_runtime_type", None), stmt.value
        )
        self._writeln(self._return_stmt(value))

    def _try_stmt_form_int_rhs(self, value_expr: Expression) -> tuple[str, bool] | None:
        """Raw RHS for an Int-arithmetic assignment plus whether the target
        needs a post-assignment bits check.

        The statement form (assign raw, then check the target name) saves
        the assignment-expression temp of the inline guard. Nothing can
        observe the over-limit value it binds first: the check panics.
        """
        if self._in_comprehension_iterable:
            return None
        if self._is_int_addsub(value_expr):
            binary = cast(BinaryOp, value_expr)
            left = self._compile_addsub_operand(binary.left)
            right = self._compile_addsub_operand(binary.right)
            raw = f"(({left}) {binary.operator} ({right}))"
            operand_is_chain = self._is_transient_chain_node(
                binary.left
            ) or self._is_transient_chain_node(binary.right)
            needs_check = operand_is_chain or not self._has_growth_free_addend(binary)
            if needs_check:
                self._trace_candidate("_int_oob", value_expr.location)
            return raw, needs_check
        if self._is_growth_free_mul(value_expr) or (
            isinstance(value_expr, BinaryOp)
            and value_expr.operator == "*"
            and is_int_type(value_expr.left)
            and is_int_type(value_expr.right)
        ):
            binary = cast(BinaryOp, value_expr)
            left = self._compile_addsub_operand(binary.left)
            right = self._compile_addsub_operand(binary.right)
            self._trace_candidate("_int_oob", value_expr.location)
            return f"(({left}) * ({right}))", True
        return None

    def _writeln_int_bits_check(self, name: str) -> None:
        """Emit the statement-form integer-bits check for *name*."""
        self._writeln(f"if {name}.bit_length() > _MAX_INTEGER_BITS: _int_oob({name})")

    def _compile_assign_statement(self, stmt: AssignStatement) -> None:
        if self._compile_growth(stmt):
            return
        expected_type = getattr(stmt, "_expected_runtime_type", None)
        if not self._expected_runtime_type_is_float(expected_type):
            stmt_form = self._try_stmt_form_int_rhs(stmt.value)
            if stmt_form is not None:
                raw, needs_check = stmt_form
                name = self._compiled_identifier_name(stmt.target)
                self._writeln(f"{name} = {raw}")
                if needs_check:
                    self._writeln_int_bits_check(name)
                return
        value = self._compile_expr(stmt.value)
        value = self._bound_value(
            value, stmt.value, expected_type, owns=stmt._owns_value, mutable=True
        )
        value = self._promote_expr_to_expected_float(value, expected_type, stmt.value)
        self._writeln(f"{self._compiled_identifier_name(stmt.target)} = {value}")

    # ``_compile_{index_assign,field_assign}_statement`` live on
    # ``BaseCompiler`` — both differ between Python and JS only in the
    # per-statement terminator (none vs ``;``), supplied by
    # ``_statement_terminator`` below.  #622 slice 2.

    def _compile_match_statement(self, stmt: MatchStatement) -> None:
        """Compile a match statement using if-elif chain (with flag for guarded arms)."""
        scrutinee = self._compile_expr(stmt.scrutinee)
        scrutinee_var = self._fresh_temp()
        self._writeln(f"{scrutinee_var} = {scrutinee}")

        has_guards = any(arm.guard is not None for arm in stmt.arms)

        if has_guards:
            # Use a flag-based approach when guards are present, since a
            # pattern can match but a guard can fail, requiring fallthrough.
            matched_var = self._fresh_temp()
            self._writeln(f"{matched_var} = False")
            for arm in stmt.arms:
                cond, bindings = self._compile_pattern_condition(
                    arm.pattern, scrutinee_var
                )
                self._writeln(f"if not {matched_var} and {cond}:")
                self._indent()
                with self._block_scope():
                    targets = {
                        self._mangle_name(name): self._declare_block_binding(name)
                        for name in sorted(self._pattern_bound_names(arm.pattern))
                    }
                    for var_name, expr in bindings:
                        self._writeln(f"{targets[var_name]} = {expr}")
                    if arm.guard is not None:
                        guard_code = self._compile_expr(arm.guard)
                        self._writeln(f"if {guard_code}:")
                        self._indent()
                        if arm.body:
                            for s in arm.body:
                                self._compile_statement(s)
                        self._writeln(f"{matched_var} = True")
                        self._dedent()
                    else:
                        if arm.body:
                            for s in arm.body:
                                self._compile_statement(s)
                        self._writeln(f"{matched_var} = True")
                self._dedent()
            self._writeln(f"if not {matched_var}:")
            self._indent()
            self._writeln('raise RuntimeError("No matching pattern")')
            self._dedent()
        else:
            # Simple if-elif chain when no guards are present
            first = True
            for arm in stmt.arms:
                keyword = "if" if first else "elif"
                first = False
                cond, bindings = self._compile_pattern_condition(
                    arm.pattern, scrutinee_var
                )
                self._writeln(f"{keyword} {cond}:")
                self._indent()
                with self._block_scope():
                    targets = {
                        self._mangle_name(name): self._declare_block_binding(name)
                        for name in sorted(self._pattern_bound_names(arm.pattern))
                    }
                    for var_name, expr in bindings:
                        self._writeln(f"{targets[var_name]} = {expr}")
                    if arm.body:
                        for s in arm.body:
                            self._compile_statement(s)
                    else:
                        self._writeln("pass")
                self._dedent()
            self._writeln("else:")
            self._indent()
            self._writeln('raise RuntimeError("No matching pattern")')
            self._dedent()

    def _compile_pattern_condition(
        self, pattern: Pattern, scrutinee: str
    ) -> tuple[str, list[tuple[str, str]]]:
        """
        Compile a pattern to a condition and list of bindings.

        Returns:
            (condition_string, [(var_name, expr_string), ...])
        """
        bindings: list[tuple[str, str]] = []

        if isinstance(pattern, WildcardPattern):
            return ("True", bindings)

        if isinstance(pattern, VariablePattern):
            bindings.append((self._mangle_name(pattern.name), scrutinee))
            return ("True", bindings)

        if isinstance(pattern, LiteralPattern):
            value = pattern.value
            if isinstance(value, str):
                # Must reuse the same escaping as StringLiteral expression
                # codegen — a naive f'"{value}"' produces invalid Python
                # for any pattern containing a quote or backslash.
                value = self._emit_python_string_literal(value)
            elif isinstance(value, bool):
                value = "True" if value else "False"
            elif isinstance(value, float):
                value = self._compile_float_literal(value)
            elif isinstance(value, int):
                # Pattern literals keep the runtime guard unconditionally:
                # tightened _GENO_MAX_INTEGER_BITS limits must reject them at
                # match time (see test_compiled_int_literal_pattern_honors_bit_limit).
                value = f"_check_collection_size({value})"
            return (f"{scrutinee} == {value}", bindings)

        if isinstance(pattern, ConstructorPattern):
            # Check constructor name
            if pattern.constructor == "None":
                cond = f"isinstance({scrutinee}, _None)"
            elif pattern._constructor_not_in_scope:
                cond = f"type({scrutinee}).__name__ == {pattern.constructor!r}"
            else:
                cond = (
                    f"isinstance({scrutinee}, {self._mangle_name(pattern.constructor)})"
                )

            # Handle subpatterns
            resolved_ctor = pattern._resolved_constructor or pattern.constructor
            for i, subpat in enumerate(pattern.subpatterns):
                # Get field name from type definition
                field_name = (
                    pattern.field_names[i]
                    if pattern.field_names is not None
                    else (
                        pattern._constructor_field_names[i]
                        if i < len(pattern._constructor_field_names)
                        else self._get_constructor_field_name(resolved_ctor, i)
                    )
                )
                field_access = f"get_field({scrutinee}, {field_name!r})"

                sub_cond, sub_bindings = self._compile_pattern_condition(
                    subpat, field_access
                )
                if sub_cond != "True":
                    cond = f"({cond}) and ({sub_cond})"
                bindings.extend(sub_bindings)

            return (cond, bindings)

        if isinstance(pattern, TuplePattern):
            # Compiled tuples are Python tuples, so the arity check is exact and
            # never aliases a list of the same length.
            cond = (
                f"isinstance({scrutinee}, tuple) "
                f"and len({scrutinee}) == {len(pattern.elements)}"
            )
            for i, elem_pat in enumerate(pattern.elements):
                sub_cond, sub_bindings = self._compile_pattern_condition(
                    elem_pat, f"{scrutinee}[{i}]"
                )
                if sub_cond != "True":
                    cond = f"({cond}) and ({sub_cond})"
                bindings.extend(sub_bindings)
            return (cond, bindings)

        if isinstance(pattern, ListPattern):
            # Check for rest pattern
            rest_index = None
            for i, elem_pat in enumerate(pattern.elements):
                if isinstance(elem_pat, RestPattern):
                    rest_index = i
                    break

            if rest_index is not None:
                fixed_before = rest_index
                fixed_after = len(pattern.elements) - rest_index - 1
                min_required = fixed_before + fixed_after
                cond = f"isinstance({scrutinee}, list) and len({scrutinee}) >= {min_required}"

                # Elements before rest
                for i in range(fixed_before):
                    elem_access = f"{scrutinee}[{i}]"
                    sub_cond, sub_bindings = self._compile_pattern_condition(
                        pattern.elements[i], elem_access
                    )
                    if sub_cond != "True":
                        cond = f"({cond}) and ({sub_cond})"
                    bindings.extend(sub_bindings)

                # Rest binding
                rest_pat = pattern.elements[rest_index]
                if isinstance(rest_pat, RestPattern) and rest_pat.name is not None:
                    if fixed_after > 0:
                        bindings.append(
                            (
                                self._mangle_name(rest_pat.name),
                                f"{scrutinee}[{fixed_before}:{-fixed_after}]",
                            )
                        )
                    else:
                        bindings.append(
                            (
                                self._mangle_name(rest_pat.name),
                                f"{scrutinee}[{fixed_before}:]",
                            )
                        )

                # Elements after rest
                for i in range(fixed_after):
                    pat_idx = rest_index + 1 + i
                    elem_access = f"{scrutinee}[{-(fixed_after - i)}]"
                    sub_cond, sub_bindings = self._compile_pattern_condition(
                        pattern.elements[pat_idx], elem_access
                    )
                    if sub_cond != "True":
                        cond = f"({cond}) and ({sub_cond})"
                    bindings.extend(sub_bindings)
            else:
                cond = f"isinstance({scrutinee}, list) and len({scrutinee}) == {len(pattern.elements)}"

                for i, elem_pat in enumerate(pattern.elements):
                    elem_access = f"{scrutinee}[{i}]"
                    sub_cond, sub_bindings = self._compile_pattern_condition(
                        elem_pat, elem_access
                    )
                    if sub_cond != "True":
                        cond = f"({cond}) and ({sub_cond})"
                    bindings.extend(sub_bindings)

            return (cond, bindings)

        return ("True", bindings)

    # =========================================================================
    # Expressions
    # =========================================================================

    def _compile_expr(self, expr: Expression) -> str:
        """Compile an expression to a Python expression string."""
        expr_type = type(expr)

        if expr_type is IntegerLiteral:
            int_expr = cast(IntegerLiteral, expr)
            # An Int literal in a Float position is a Float value.  The JS
            # backend already renders it as one, so emitting a Python int
            # here made the same program print `3` on one backend and `3.0`
            # on the other -- visible through to_string and json_to_string.
            if self._expected_runtime_type_is_float(
                getattr(expr, "_expected_runtime_type", None)
            ):
                return self._compile_expected_float_literal(int_expr.value)
            return self._compile_int_literal(int_expr.value)

        if expr_type is FloatLiteral:
            float_expr = cast(FloatLiteral, expr)
            return self._compile_float_literal(float_expr.value)

        if expr_type is StringLiteral:
            string_expr = cast(StringLiteral, expr)
            return self._compile_string_literal(string_expr.value)

        if expr_type is FStringExpr:
            return self._compile_fstring_expr(cast(FStringExpr, expr))

        if expr_type is BooleanLiteral:
            bool_expr = cast(BooleanLiteral, expr)
            return "True" if bool_expr.value else "False"

        if expr_type is Identifier:
            identifier = cast(Identifier, expr)
            return self._function_value(
                identifier, self._compile_identifier(identifier)
            )

        if expr_type is TypeIdentifier:
            type_identifier = cast(TypeIdentifier, expr)
            if type_identifier.name == "None":
                return "None_"
            # Check if this is a nullary constructor (type variant with no fields)
            variant = self._constructor_to_variant.get(type_identifier.name)
            name = self._mangle_name(type_identifier.name)
            if variant is not None and not variant.fields:
                return f"{name}()"
            return name

        if expr_type is PlaceholderExpr:
            return self._piped_values[-1]

        if expr_type is MapLiteral:
            return self._compile_map_literal(cast(MapLiteral, expr))

        if expr_type is ListLiteral:
            return self._compile_list_literal(cast(ListLiteral, expr))

        if expr_type is BinaryOp:
            binary_code = self._compile_binary_op(cast(BinaryOp, expr))
            if self._trace is not None:
                self._trace_operator(cast(BinaryOp, expr), binary_code)
            return binary_code

        if expr_type is UnaryOp:
            unary_code = self._compile_unary_op(cast(UnaryOp, expr))
            if self._trace is not None:
                self._trace_operator(cast(UnaryOp, expr), unary_code)
            return unary_code

        if expr_type is FunctionCall:
            return self._run_async_once(
                expr,
                self._promote_trait_result(
                    self._compile_function_call(cast(FunctionCall, expr)),
                    cast(FunctionCall, expr).function,
                ),
            )

        if expr_type is IndexAccess:
            index_expr = cast(IndexAccess, expr)
            target = self._compile_expr(index_expr.target)
            index = self._compile_index(index_expr)
            self._trace_candidate("_safe_index", expr.location)
            return f"_safe_index({target}, {index})"

        if expr_type is FieldAccess:
            field_access = cast(FieldAccess, expr)
            return self._function_value(
                field_access, self._compile_field_access(field_access)
            )

        if expr_type is Pipeline:
            return self._run_async_once(
                expr, self._compile_pipeline(cast(Pipeline, expr))
            )

        if expr_type is LambdaExpr:
            return self._compile_lambda(cast(LambdaExpr, expr))

        if expr_type is ConstructorCall:
            return self._compile_constructor_call(cast(ConstructorCall, expr))

        if expr_type is TupleExpr:
            return self._compile_tuple_literal(cast(TupleExpr, expr))

        if expr_type is MatchExpr:
            return self._compile_match_expr(cast(MatchExpr, expr))

        if expr_type is TypedHole:
            typed_hole = cast(TypedHole, expr)
            self._trace_candidate("_typed_hole", expr.location)
            escaped_name = typed_hole.name.replace("\\", "\\\\").replace('"', '\\"')
            return f'_typed_hole("{escaped_name}")'

        if expr_type is PropagateExpr:
            return self._compile_propagate(cast(PropagateExpr, expr))

        if expr_type is WithExpr:
            return cast(str, self._compile_with_expr(cast(WithExpr, expr)))

        if expr_type is ListComprehension:
            return self._compile_list_comprehension(cast(ListComprehension, expr))

        if expr_type is AwaitExpr:
            await_expr = cast(AwaitExpr, expr)
            inner = self._compile_await_operand(await_expr.expr)
            self._trace_candidate(TRACE_AWAIT_KEY, expr.location)
            return f"(await {inner})"

        return self._compile_expr_slowpath(expr)

    def _trace_operator(self, expr: BinaryOp | UnaryOp, code: str) -> None:
        """Record the runtime helper an operator's compiled form fails in."""
        match = _TRACE_LEADING_HELPER.match(code)
        if match is not None:
            if match.group(1) != "bool":
                self._trace_candidate(match.group(1), expr.location)
            return
        if not isinstance(expr, BinaryOp):
            return
        if expr.operator in ("/", "%") and is_int_type(expr.left):
            # The inline form falls back to the helper for a zero divisor.
            helper = "_int_div" if expr.operator == "/" else "_int_mod"
            self._trace_candidate(helper, expr.location)
        elif expr.operator in ("+", "-", "*") and code.startswith("(_temp_"):
            self._trace_candidate("_int_oob", expr.location)

    def _compile_int_literal(self, value: int) -> str:
        """Emit an integer literal, skipping the runtime guard when provably safe.

        A constant cannot grow at runtime, so the integer-bits guard only
        matters for literals large enough to plausibly exceed a configured
        limit. Small literals compile to plain Python constants (the JS
        backend already emits all literals raw under a compile-time bound);
        larger literals keep the runtime check so tightened
        _GENO_MAX_INTEGER_BITS limits are still honored. Pattern literals
        are guarded unconditionally in _compile_pattern_condition.
        """
        if value.bit_length() <= _RAW_INT_LITERAL_MAX_BITS:
            return str(value)
        return f"_check_collection_size({value})"

    def _compile_expected_float_literal(self, value: int) -> str:
        """Promote only after checking the original Int against runtime limits."""
        return f"_promote_int_to_float({self._compile_int_literal(value)})"

    def _compile_string_literal(self, value: str) -> str:
        """Emit a string literal with its size check inlined.

        The length is known at compile time, so the runtime
        _check_collection_size call reduces to a constant comparison against
        the (runtime-configurable) _MAX_COLLECTION_SIZE; the cold branch
        delegates to _check_collection_kind, which raises the identical
        \"String size exceeds limit\" error. Behavior under tightened limits
        is unchanged: the literal still raises when (and only when) it is
        evaluated.
        """
        literal = self._emit_python_string_literal(value)
        return self._check_literal_size(literal, "String", len(value))

    @staticmethod
    def _check_literal_size(literal: str, kind: str, size: int) -> str:
        """Check the size of a *literal* only: its parts are checked as they
        are made, so walking them again would cost what they hold."""
        if size == 0:
            # An empty value can never exceed a size limit.
            return literal
        return (
            f"({literal} if {size} <= _MAX_COLLECTION_SIZE"
            f' else _check_collection_kind("{kind}", {size}))'
        )

    def _compile_list_literal(self, expr: ListLiteral) -> str:
        elements = ", ".join(map(self._compile_stored_value, expr.elements))
        return self._check_literal_size(f"[{elements}]", "List", len(expr.elements))

    def _compile_tuple_literal(self, expr: TupleExpr) -> str:
        if not expr.elements:
            return "None"
        elements = ", ".join(map(self._compile_stored_value, expr.elements))
        if len(expr.elements) == 1:
            elements += ","
        return self._check_literal_size(f"({elements})", "Tuple", len(expr.elements))

    def _compile_expr_slowpath(self, expr: Expression) -> str:
        """Compatibility fallback for expression subclasses."""
        if isinstance(expr, IntegerLiteral):
            if self._expected_runtime_type_is_float(
                getattr(expr, "_expected_runtime_type", None)
            ):
                return self._compile_expected_float_literal(expr.value)
            return self._compile_int_literal(expr.value)

        if isinstance(expr, FloatLiteral):
            return self._compile_float_literal(expr.value)

        if isinstance(expr, StringLiteral):
            return self._compile_string_literal(expr.value)

        if isinstance(expr, FStringExpr):
            return self._compile_fstring_expr(expr)

        if isinstance(expr, BooleanLiteral):
            return "True" if expr.value else "False"

        if isinstance(expr, Identifier):
            return self._function_value(expr, self._compile_identifier(expr))

        if isinstance(expr, TypeIdentifier):
            if expr.name == "None":
                return "None_"
            variant = self._constructor_to_variant.get(expr.name)
            name = self._mangle_name(expr.name)
            if variant is not None and not variant.fields:
                return f"{name}()"
            return name

        if isinstance(expr, MapLiteral):
            return self._compile_map_literal(expr)

        if isinstance(expr, ListLiteral):
            return self._compile_list_literal(expr)

        if isinstance(expr, BinaryOp):
            return self._compile_binary_op(expr)

        if isinstance(expr, UnaryOp):
            return self._compile_unary_op(expr)

        if isinstance(expr, FunctionCall):
            call = self._compile_function_call(expr)
            return self._run_async_once(
                expr, self._promote_trait_result(call, expr.function)
            )

        if isinstance(expr, IndexAccess):
            target = self._compile_expr(expr.target)
            index = self._compile_index(expr)
            return f"_safe_index({target}, {index})"

        if isinstance(expr, FieldAccess):
            return self._function_value(expr, self._compile_field_access(expr))

        if isinstance(expr, Pipeline):
            return self._run_async_once(expr, self._compile_pipeline(expr))

        if isinstance(expr, LambdaExpr):
            return self._compile_lambda(expr)

        if isinstance(expr, ConstructorCall):
            return self._compile_constructor_call(expr)

        if isinstance(expr, TupleExpr):
            return self._compile_tuple_literal(expr)

        if isinstance(expr, MatchExpr):
            return self._compile_match_expr(expr)

        if isinstance(expr, TypedHole):
            self._trace_candidate("_typed_hole", expr.location)
            escaped_name = expr.name.replace("\\", "\\\\").replace('"', '\\"')
            return f'_typed_hole("{escaped_name}")'

        if isinstance(expr, PropagateExpr):
            return self._compile_propagate(expr)

        if isinstance(expr, WithExpr):
            return cast(str, self._compile_with_expr(expr))

        if isinstance(expr, ListComprehension):
            return self._compile_list_comprehension(expr)

        if isinstance(expr, AwaitExpr):
            inner = self._compile_await_operand(expr.expr)
            return f"(await {inner})"

        raise CompileError(f"Unsupported expression node: {type(expr).__name__}")

    def _compile_propagate(self, expr: PropagateExpr) -> str:
        operand = self._promote_to_float_shape(
            self._compile_expr(expr.operand), expr._propagated_promotion
        )
        return f"_propagate({operand})"

    def _compile_list_comprehension(self, expr: ListComprehension) -> str:
        iterable = self._compile_comprehension_iterable(expr.iterable)
        if not isinstance(expr.iterable, ListLiteral):
            # A literal promotes its own elements.
            iterable = self._promote_expr_to_expected_float(
                iterable, expr.iterable._expected_runtime_type, expr.iterable
            )
        with self._comprehension_scope(expr.variable) as var:
            elem = self._compile_stored_value(expr.element_expr)
            condition = (
                f" if {self._compile_expr(expr.condition)}"
                if expr.condition is not None
                else ""
            )
        result = f"_check_value_size([{elem} for {var} in {iterable}{condition}])"
        if _awaits_directly([expr.element_expr, expr.condition]):
            return _expose_await(result)
        return result

    def _compile_map_literal(self, expr: MapLiteral) -> str:
        pairs = ", ".join(
            f"({self._compile_stored_value(entry.key)}, "
            f"{self._compile_stored_value(entry.value)})"
            for entry in expr.entries
        )
        return f"_map_literal([{pairs}])"

    @staticmethod
    def _is_float_type(expr: Expression) -> bool:
        """Check if a typechecked expression has Float type."""
        from .types import FloatType

        t = getattr(expr, "_resolved_type", None)
        return isinstance(t, FloatType)

    @staticmethod
    def _expected_runtime_type_is_float(expected_type: object) -> bool:
        if isinstance(expected_type, FloatType):
            return True
        return (
            isinstance(expected_type, SimpleType)
            and expected_type.name == "Float"
            and not expected_type.type_params
        )

    def _promote_expr_to_expected_float(
        self, value: str, expected_type: object, source: object = None
    ) -> str:
        if self._expected_runtime_type_is_float(expected_type):
            return f"_promote_int_to_float({value})"
        # The checker's `_float_promotion` on the source expression leaves out
        # positions already typed Float, so those values are not copied.
        shape = getattr(source, "_float_promotion", FLOAT_PROMOTION_UNKNOWN)
        if shape is FLOAT_PROMOTION_UNKNOWN:
            shape = float_shape(expected_type)
        return self._promote_to_float_shape(value, shape)

    def _promote_trait_result(self, call: str, callee: Expression) -> str:
        """Widen the result of a trait method called through a bound (#137)."""
        if not isinstance(callee, Identifier):
            return call
        return self._promote_to_float_shape(call, callee._trait_result_promotion)

    @staticmethod
    def _promote_to_float_shape(value: str, shape: object) -> str:
        if shape is None:
            return value
        if shape == "F":
            return f"_promote_int_to_float({value})"
        # An Int inside a Float list, Option, Result, tuple or map (#137).
        return f"_promote_float_shape({value}, {shape!r})"

    _call_snapshot_helper = "_geno_unshared_part"
    _deep_copy_helper = "_geno_deepcopy"

    def _compile_call_argument(self, value: Expression) -> str:
        """Snapshot a call argument and widen it for a Float parameter (#137)."""
        shape = value._float_promotion
        if shape is FLOAT_PROMOTION_UNKNOWN:
            shape = None
        return self._promote_to_float_shape(
            super()._compile_call_argument(value), shape
        )

    def _compile_stored_value(self, item: Expression) -> str:
        """Compile the value of a field or an item, widened for its type (#137)."""
        value = self._compile_expr(item)
        if item._float_promotion is None or isinstance(
            item, (ListLiteral, MapLiteral, TupleExpr)
        ):
            return value  # typed Float already, or widens its own parts
        return self._promote_expr_to_expected_float(
            value, item._expected_runtime_type, item
        )

    @staticmethod
    def _is_indexable_type(expr: Expression) -> bool:
        """Check if a typechecked expression has List, String, or Bytes type."""
        from .types import BytesType, ListType, StringType

        t = getattr(expr, "_resolved_type", None)
        return isinstance(t, (ListType, StringType, BytesType))

    def _compile_comprehension_iterable(self, iterable: Expression) -> str:
        """Compile a comprehension's iterable with assignment expressions
        disabled, since Python rejects them in that position."""
        self._in_comprehension_iterable += 1
        try:
            return self._compile_expr(iterable)
        finally:
            self._in_comprehension_iterable -= 1

    def _compile_int_arith_guarded(self, left: str, op: str, right: str) -> str:
        """Inline the integer-bits guard for statically Int + / - / *.

        Static Int operands are runtime ints (Int-where-Float only widens the
        other direction), so the str/list size pre-checks in the generic
        _safe_* helpers cannot apply; the only required guard is the integer
        bit-length ceiling. Emitting it inline keeps the exact raise
        condition and message (via the _int_oob cold path, which reads the
        runtime-configured _MAX_INTEGER_BITS) while avoiding a Python
        function call on every arithmetic operation.

        Python forbids assignment expressions inside a comprehension's
        iterable, so those positions use the equivalent guarded call form.
        """
        if self._in_comprehension_iterable:
            return f"_check_int_bits(({left}) {op} ({right}))"
        t = self._fresh_temp()
        return (
            f"({t} if ({t} := ({left}) {op} ({right})).bit_length()"
            f" <= _MAX_INTEGER_BITS else _int_oob({t}))"
        )

    def _compile_int_divmod_by_literal(
        self, expr: BinaryOp, left: str, py_op: str
    ) -> str | None:
        """Inline Int / and % when the divisor is a positive integer literal.

        With a positive constant divisor, division by zero is impossible and
        the result magnitude never exceeds the operands', so no runtime guard
        is needed; only Python's floor semantics must be corrected to Geno's
        truncation-toward-zero for negative dividends:
        ``a % 10`` -> ``(a % 10 if a >= 0 else -(-a % 10))``.

        Returns None when the divisor is not a positive small literal, where
        the dividend would need an assignment expression in a position that
        forbids one, or for ``**``-style growth cases — callers then fall
        back to the guarded helper call.
        """
        divisor = expr.right
        if (
            not isinstance(divisor, IntegerLiteral)
            or divisor.value <= 0
            or divisor.value.bit_length() > _RAW_INT_LITERAL_MAX_BITS
        ):
            return None
        lit = divisor.value
        if isinstance(expr.left, (Identifier, IntegerLiteral)):
            # Side-effect free and cheap to re-evaluate: no temp needed.
            return f"(({left}) {py_op} {lit} if ({left}) >= 0 else -(-({left}) {py_op} {lit}))"
        if self._in_comprehension_iterable:
            return None
        t = self._fresh_temp()
        return (
            f"({t} {py_op} {lit} if ({t} := ({left})) >= 0 else -(-{t} {py_op} {lit}))"
        )

    def _compile_int_divmod_simple(
        self, expr: BinaryOp, left: str, right: str, py_op: str
    ) -> str | None:
        """Inline Int / and % for side-effect-free operands.

        Python's floor // and % agree with Geno's truncation-toward-zero
        semantics whenever the dividend is non-negative and the divisor is
        positive — the overwhelmingly common case — so emit the raw operator
        behind that runtime test and fall back to the guarded helper (which
        also produces the division-by-zero error) otherwise. Restricted to
        identifier/literal operands so re-evaluating them is free and no
        assignment expression is needed.
        """
        if not isinstance(expr.left, (Identifier, IntegerLiteral)) or not isinstance(
            expr.right, (Identifier, IntegerLiteral)
        ):
            return None
        helper = "_int_div" if py_op == "//" else "_int_mod"
        return (
            f"(({left}) {py_op} ({right}) if ({left}) >= 0 < ({right})"
            f" else {helper}(({left}), ({right})))"
        )

    @staticmethod
    def _has_growth_free_addend(expr: BinaryOp) -> bool:
        """True when either operand of an Int +/- is a small integer literal.

        See _GROWTH_FREE_ADDEND_MAX_BITS: adding/subtracting a bounded
        constant cannot produce integer-bomb growth, so the bits guard is
        skipped for these operations.
        """
        for operand in (expr.left, expr.right):
            if (
                type(operand) is IntegerLiteral
                and operand.value.bit_length() <= _GROWTH_FREE_ADDEND_MAX_BITS
            ):
                return True
        return False

    @staticmethod
    def _is_int_addsub(expr: Expression) -> bool:
        """True for an Int +/- node (both operands statically Int)."""
        return (
            isinstance(expr, BinaryOp)
            and expr.operator in ("+", "-")
            and is_int_type(expr.left)
            and is_int_type(expr.right)
        )

    @staticmethod
    def _is_growth_free_mul(expr: Expression) -> bool:
        """True for an Int * node with a small integer literal operand.

        Multiplying by a bounded constant adds at most ~33 bits per chain
        level — additive in compile-time expression depth, unlike var*var
        whose bit lengths add and can amplify exponentially with depth — so
        such nodes may compile raw in transient positions where a consuming
        root guard (or a comparison's bool result) bounds what escapes.
        """
        if not (
            isinstance(expr, BinaryOp)
            and expr.operator == "*"
            and is_int_type(expr.left)
            and is_int_type(expr.right)
        ):
            return False
        return any(
            type(operand) is IntegerLiteral
            and operand.value.bit_length() <= _GROWTH_FREE_ADDEND_MAX_BITS
            for operand in (expr.left, expr.right)
        )

    def _is_transient_chain_node(self, expr: Expression) -> bool:
        """True for nodes that may compile raw under a guarded consumer."""
        return self._is_int_addsub(expr) or self._is_growth_free_mul(expr)

    def _try_compile_raw_len(self, operand: Expression) -> str | None:
        """Emit raw len() for a length() call in a transient position.

        Mirrors the length() builtin fast path's gating. Only used where the
        result does not escape (comparison operands and operands of guarded
        Int +/- roots): a materialized container's length is bounded by
        process memory, and any over-limit arithmetic combining it is still
        caught by the consuming root guard.
        """
        if (
            isinstance(operand, FunctionCall)
            and operand._resolved_builtin_name == LENGTH_FAST_PATH_BUILTIN
            and len(operand.arguments) == 1
            and operand.arguments[0].name is None
        ):
            value_expr = operand.arguments[0].value
            if has_len_fast_path(value_expr):
                return f"len({self._compile_expr(value_expr)})"
        return None

    def _compile_addsub_operand(self, operand: Expression) -> str:
        """Compile an operand consumed directly by a guarded Int +/-.

        Within a pure Int +/- chain only the root needs the bits guard: each
        +/- level can raise the bit length by at most one, the chain depth
        is fixed at compile time, and the consuming operation re-checks the
        combined result, so intermediates cannot bomb and every escaping
        value is still validated. Multiplication and other growth vectors
        are not part of such chains and keep their own guards. length()
        calls compile to raw len() here for the same reason.
        """
        if self._is_transient_chain_node(operand):
            binary = cast(BinaryOp, operand)
            split = self._split_operator_chain(binary)
            if split is not None:
                return split
            left = self._compile_addsub_operand(binary.left)
            right = self._compile_addsub_operand(binary.right)
            return f"(({left}) {binary.operator} ({right}))"
        if type(operand) is StringLiteral:
            # A literal compared (bool result) or combined under a guarded
            # root cannot escape this expression, so its size check is
            # unnecessary here.
            return self._emit_python_string_literal(operand.value)
        raw_len = self._try_compile_raw_len(operand)
        if raw_len is not None:
            return raw_len
        return self._compile_expr(operand)

    def _split_operator_chain(self, expr: BinaryOp) -> str | None:
        """Compile a chain such as ``a + b + ...`` too long to nest in steps.

        Each step starts from the value the one before it left in a list, so
        operands and operators still run in order. A chain that awaits keeps
        the nested form: Python 3.10 has no `await` in a comprehension nested
        in another.
        """
        chain = [expr]
        while isinstance(chain[-1].left, BinaryOp):
            chain.append(chain[-1].left)
        if len(chain) <= _MAX_NESTED_OPERATORS or _awaits_directly([expr]):
            return None
        chain.reverse()
        values = self._fresh_temp()
        steps = []
        with self._with_name_overrides({values: f"{values}[-1]"}):
            for start in range(0, len(chain), _MAX_NESTED_OPERATORS):
                step = chain[start]
                if start:
                    done = step.left
                    step = copy(step)
                    step.left = Identifier(done.location, values)
                    step.left._resolved_type = done._resolved_type
                    step.left._expected_runtime_type = done._expected_runtime_type
                    step.left._float_promotion = done._float_promotion
                for operator in chain[start + 1 : start + _MAX_NESTED_OPERATORS]:
                    left, step = step, copy(operator)
                    step.left = left
                steps.append(f"{values}.append({self._compile_expr(step)})")
        return f"[({', '.join(steps)}, {values}[-1])[-1] for {values} in ([],)][0]"

    def _compile_binary_op(self, expr: BinaryOp) -> str:
        """Compile a binary operation."""
        split = self._split_operator_chain(expr)
        if split is not None:
            return split
        if expr.operator == SLICE_OPERATOR:
            target = self._compile_expr(expr.left)
            start, stop = (
                "None" if bound is None else self._compile_expr(bound)
                for bound in slice_bounds(expr)
            )
            return f"_geno_slice({target}, {start}, {stop})"
        if expr.operator == FORMAT_OPERATOR:
            value = self._compile_expr(expr.left)
            spec = self._emit_python_string_literal(
                cast(StringLiteral, expr.right).value
            )
            kind = repr(expr._resolved_builtin_name)
            return f"_geno_format_spec({value}, {spec}, {kind})"
        if expr._resolved_builtin_name == "concat":
            # List + List: concat's arguments, widened like any Int list
            # passed where a Float list is expected.
            concat = self._builtin_reference("concat")
            left = self._compile_call_argument(expr.left)
            right = self._compile_call_argument(expr.right)
            return f"{concat}({left}, {right})"
        if expr.operator == "in":
            member = expr._resolved_builtin_name
            runtime = "None" if member is None else self._builtin_reference(member)
            left = self._compile_expr(expr.left)
            right = self._compile_expr(expr.right)
            return f"_geno_in({left}, {right}, {runtime})"
        # Numeric operands still use guarded helpers for +, *, and - because
        # Geno permits Int values where Float is expected, so runtime values may
        # be Python ints even when the static operand type is Float.
        both_numeric = is_numeric_type(expr.left) and is_numeric_type(expr.right)
        both_int = is_int_type(expr.left) and is_int_type(expr.right)

        # Int +/- compiles its operands through the chain-aware path, so it
        # must dispatch before the generic operand compilation below (which
        # can have write side effects and must run exactly once).
        if expr.operator in ("+", "-") and both_int:
            op = expr.operator
            operand_is_chain = self._is_transient_chain_node(
                expr.left
            ) or self._is_transient_chain_node(expr.right)
            left = self._compile_addsub_operand(expr.left)
            right = self._compile_addsub_operand(expr.right)
            if not operand_is_chain and self._has_growth_free_addend(expr):
                # A checked value +/- a bounded constant cannot bomb;
                # raw-chain operands instead require the root guard.
                return f"(({left}) {op} ({right}))"
            return self._compile_int_arith_guarded(left, op, right)

        # Int * roots guard their own result; operands may use the raw
        # transient forms since the root guard re-checks the product.
        if expr.operator == "*" and both_int:
            left = self._compile_addsub_operand(expr.left)
            right = self._compile_addsub_operand(expr.right)
            return self._compile_int_arith_guarded(left, "*", right)

        # Comparison results are transient bools, so operands may use the
        # unguarded chain/len forms; over-limit values cannot escape a
        # comparison. Dispatched early for the same single-compile reason.
        if expr.operator in ("==", "!=", "<", ">", "<=", ">="):
            left = self._compile_addsub_operand(expr.left)
            right = self._compile_addsub_operand(expr.right)
            if expr.operator in ("==", "!=") and (
                needs_structural_equality(expr.left, self._copy_elision_plan)
                and needs_structural_equality(expr.right, self._copy_elision_plan)
            ):
                negation = "not " if expr.operator == "!=" else ""
                return f"({negation}_geno_equal({left}, {right}))"
            return f"({left} {expr.operator} {right})"

        left = self._compile_expr(expr.left)
        right = self._compile_expr(expr.right)

        # Division: emit specialized calls when types are known to avoid isinstance
        if expr.operator == "/":
            if both_int:
                inline = self._compile_int_divmod_by_literal(expr, left, "//")
                if inline is not None:
                    return inline
                inline = self._compile_int_divmod_simple(expr, left, right, "//")
                if inline is not None:
                    return inline
                return f"_int_div({left}, {right})"
            if both_numeric:
                return f"_float_div({left}, {right})"
            return f"_safe_div({left}, {right})"

        # Addition / subtraction on non-Int operands keep the generic
        # helpers (string/list size guards, Int-where-Float runtime ints).
        if expr.operator == "+":
            return f"_safe_add({left}, {right})"
        if expr.operator == "-":
            return f"_safe_sub({left}, {right})"

        # Multiplication on non-Int operands keeps the generic helper
        # (string/list repeat size guards, Int-where-Float runtime ints).
        if expr.operator == "*":
            return f"_safe_mul({left}, {right})"

        # Modulo: typed path uses helper to match truncation-toward-zero semantics
        if expr.operator == "%":
            if both_int:
                inline = self._compile_int_divmod_by_literal(expr, left, "%")
                if inline is not None:
                    return inline
                inline = self._compile_int_divmod_simple(expr, left, right, "%")
                if inline is not None:
                    return inline
                return f"_int_mod({left}, {right})"
            if both_numeric:
                return f"_numeric_mod({left}, {right})"
            return f"_safe_mod({left}, {right})"

        # Short-circuit operators must return bool to match interpreter semantics
        # (Python's `and`/`or` return operand values, not necessarily bool).
        if expr.operator in ("and", "or"):
            return f"bool({left} {expr.operator} {right})"

        # Bitwise and exponentiation operators need integer size guards:
        # with negative operands & and ^ can grow the result by one bit
        # (e.g. -5 & -4 == -8, -1 ^ 7 == -8), so they keep their helpers
        # to honor tightened bit limits exactly.
        if expr.operator == "**":
            return f"_safe_pow({left}, {right})"
        if expr.operator == "&":
            return f"_safe_bitand({left}, {right})"
        if expr.operator == "^":
            return f"_safe_bitxor({left}, {right})"
        if expr.operator == "<<":
            return f"_safe_lshift({left}, {right})"
        if expr.operator == ">>":
            return f"_safe_rshift({left}, {right})"

        op_map = {
            "==": "==",
            "!=": "!=",
            "<": "<",
            ">": ">",
            "<=": "<=",
            ">=": ">=",
        }

        py_op = op_map.get(expr.operator, expr.operator)
        return f"({left} {py_op} {right})"

    def _compile_unary_op(self, expr: UnaryOp) -> str:
        """Compile a unary operation."""
        operand = self._compile_expr(expr.operand)

        if expr.operator == "-":
            return f"(-{operand})"
        elif expr.operator == "not":
            return f"(not {operand})"
        elif expr.operator == "~":
            # ~a == -a - 1 can exceed the bit limit by one (e.g. ~7 == -8),
            # so the guarded helper stays even for statically Int operands.
            return f"_safe_invert({operand})"

        return operand

    def _compile_identifier(self, expr: Identifier) -> str:
        chosen = self._callee_reference(expr)
        if chosen is not None:
            return chosen
        return self._compile_variable_read(
            expr, self._compiled_identifier_name(expr.name)
        )

    def _compile_field_access(self, expr: FieldAccess) -> str:
        target = self._compile_member_target(expr.target)
        return f"get_field({target}, {expr.field_name!r})"

    def _compile_callee(self, function: Expression) -> str:
        # What a call gives is wrapped there, so its callee needs no wrapper.
        if isinstance(function, Identifier):
            return self._compile_identifier(function)
        if isinstance(function, FieldAccess):
            return self._compile_field_access(function)
        return self._compile_expr(function)

    def _function_value(self, expr: Identifier | FieldAccess, code: str) -> str:
        """Make a named async function that is used as a value give ``Async``
        values that may be awaited again, as its direct calls do."""
        function_type = getattr(expr, "_resolved_type", None)
        if not isinstance(function_type, FuncType) or not isinstance(
            function_type.return_type, AsyncType
        ):
            return code
        if isinstance(expr, Identifier):
            # A local or parameter holds a value that came through here.
            named = not any(expr.name in names for names in self._name_overrides)
        else:
            named = (
                isinstance(expr.target, (Identifier, TypeIdentifier))
                and expr.target.name in self._module_param_names
            )
        return f"_geno_async_function({code})" if named else code

    def _compile_await_operand(self, expr: Expression) -> str:
        """An Async awaited where it is made can't be awaited again: no wrap."""
        if isinstance(expr, FunctionCall):
            return self._compile_function_call(expr)
        if isinstance(expr, Pipeline):
            return self._compile_pipeline(expr)
        return self._compile_expr(expr)

    @staticmethod
    def _run_async_once(expr: Expression | PipelineStage, code: str) -> str:
        """Wrap a call producing ``Async[T]`` so it may be awaited again (#136)."""
        if isinstance(getattr(expr, "_resolved_type", None), AsyncType):
            return f"_GenoAsync({code})"
        return code

    def _compile_function_call(self, expr: FunctionCall) -> str:
        """Compile a function call."""
        if id(expr) in self._tail_trampoline_calls:
            return self._compile_tail_trampoline_call(expr)
        if expr._json_codec is not None:
            return self._compile_typed_json_call(expr)
        has_named_args = any(arg.name for arg in expr.arguments)
        func_name = (
            expr.function.name if isinstance(expr.function, Identifier) else None
        )

        param_names = self._param_names_for_function_call(expr, func_name)

        if has_named_args and param_names is not None:
            ordered_args = self._reorder_call_args_for_compile(
                expr.arguments, param_names
            )
        else:
            ordered_args = list(expr.arguments)

        reordered_call = self._compile_reordered_call(
            expr, ordered_args, "_GENO_MISSING"
        )
        if reordered_call is not None:
            names, values, call = reordered_call
            self._trace_candidate(self._trace_callee(values[0]), expr.location)
            self._trace_indirect_call(expr.function, expr.location)
            parameters = ", ".join(names)
            arguments = ", ".join(values)
            return f"(lambda {parameters}: {call})({arguments})"

        concrete_args = [arg for arg in ordered_args if arg is not None]
        if len(concrete_args) == len(ordered_args):
            fast_path = self._compile_builtin_fast_path(
                expr._resolved_builtin_name, concrete_args
            )
            if fast_path is not None:
                if self._trace is not None:
                    for key in _FAST_PATH_TRACE_KEYS.get(
                        expr._resolved_builtin_name or "", ()
                    ):
                        self._trace_candidate(key, expr.location)
                return fast_path

        func = self._compile_callee(expr.function)
        args = ", ".join(
            "_GENO_MISSING" if arg is None else self._compile_call_argument(arg.value)
            for arg in ordered_args
        )
        self._trace_candidate(self._trace_callee(func), expr.location)
        self._trace_indirect_call(expr.function, expr.location)

        return f"{func}({args})"

    def _compile_typed_json_call(self, expr: FunctionCall) -> str:
        """`json_decode`, `json_encode` or `json_encode_pretty` with its codec.

        The codec is passed as constants (proposal 0021): nested tuples, which
        Python folds into the function's constants, so a call builds nothing.
        Keyword arguments preserve source order for mixed Geno call syntax.
        """
        codec = expr._json_codec
        parameter_names = dict(
            zip(
                map(id, self._typed_json_arguments(expr)),
                self._typed_json_parameter_names(expr),
            )
        )
        arguments = [
            f"{parameter_names[id(argument)]}="
            + self._compile_call_argument(argument.value)
            for argument in expr.arguments
        ]
        arguments.append(f"shape={codec.shape!r}")
        arguments.append(f"types={tuple(codec.types.items())!r}")
        name = self._compile_callee(expr.function)
        self._trace_candidate(self._trace_callee(name), expr.location)
        return f"{name}({', '.join(arguments)})"

    def _compile_builtin_fast_path(
        self, func_name: str | None, call_args: list[CallArg]
    ) -> str | None:
        """Inline hot builtin calls when types are statically known."""
        if func_name is None:
            return None

        if func_name == LENGTH_FAST_PATH_BUILTIN and len(call_args) == 1:
            value_expr = call_args[0].value
            if has_len_fast_path(value_expr):
                # len() of a materialized List/String/Array is bounded by
                # process memory, far below the JavaScript safe-integer
                # range, so that part of _require_safe_js_int can never
                # fire. The integer-bits check stays (inline) because
                # tightened _GENO_MAX_INTEGER_BITS limits must still reject
                # length results.
                value = self._compile_expr(value_expr)
                if self._in_comprehension_iterable:
                    return f"_require_int_bit_limit(len({value}))"
                t = self._fresh_temp()
                return (
                    f"({t} if ({t} := len({value})).bit_length()"
                    f" <= _MAX_INTEGER_BITS else _int_oob({t}))"
                )

        if func_name == "bit_or" and len(call_args) == 2:
            a_expr = call_args[0].value
            b_expr = call_args[1].value
            if is_int_type(a_expr) and is_int_type(b_expr):
                # The compiled bit_or helper is a bare `a | b` (| cannot
                # increase the larger operand's bit length), so inlining the
                # operator is exactly equivalent minus the call.
                a = self._compile_expr(a_expr)
                b = self._compile_expr(b_expr)
                return f"(({a}) | ({b}))"

        if func_name == STRING_CHAR_AT_FAST_PATH_BUILTIN and len(call_args) == 2:
            text_expr = call_args[0].value
            index_expr = call_args[1].value
            if is_string_type(text_expr) and is_int_type(index_expr):
                all_simple = is_simple_fast_path_expr(
                    text_expr
                ) and is_simple_fast_path_expr(index_expr)
                if not all_simple and self._in_comprehension_iterable:
                    # The non-simple form needs assignment expressions, which
                    # are illegal in this position; use the helper call.
                    return None
                text = self._compile_expr(text_expr)
                index = self._compile_expr(index_expr)
                if all_simple:
                    return f'({text}[{index}] if 0 <= {index} < len({text}) else "")'
                text_temp = self._fresh_temp()
                index_temp = self._fresh_temp()
                return (
                    f"(((({text_temp} := {text}) or True)"
                    f" and 0 <= ({index_temp} := {index}) < len({text_temp})"
                    f' and {text_temp}[{index_temp}]) or "")'
                )

        if func_name in SUBSTRING_FAST_PATH_BUILTINS and len(call_args) == 3:
            text_expr = call_args[0].value
            start_expr = call_args[1].value
            stop_expr = call_args[2].value
            if (
                is_string_type(text_expr)
                and is_int_type(start_expr)
                and is_int_type(stop_expr)
            ):
                all_simple = (
                    is_simple_fast_path_expr(text_expr)
                    and is_simple_fast_path_expr(start_expr)
                    and is_simple_fast_path_expr(stop_expr)
                )
                if not all_simple and self._in_comprehension_iterable:
                    return None
                text = self._compile_expr(text_expr)
                if (
                    type(start_expr) is IntegerLiteral
                    and type(stop_expr) is IntegerLiteral
                    and start_expr.value >= 0
                    and stop_expr.value >= 0
                    and start_expr.value.bit_length() <= _RAW_INT_LITERAL_MAX_BITS
                    and stop_expr.value.bit_length() <= _RAW_INT_LITERAL_MAX_BITS
                ):
                    # Python slicing clamps non-negative bounds natively, so
                    # the max/min dance is redundant for literal bounds.
                    return f"{text}[{start_expr.value}:{stop_expr.value}]"
                start = self._compile_expr(start_expr)
                stop = self._compile_expr(stop_expr)
                if all_simple:
                    return (
                        f"{text}[_builtin_max(0, {start}):"
                        f"_builtin_min(len({text}), {stop})]"
                    )
                text_temp = self._fresh_temp()
                start_temp = self._fresh_temp()
                stop_temp = self._fresh_temp()
                return (
                    f"(((({text_temp} := {text}) or True)"
                    f" and (({start_temp} := {start}) or True)"
                    f" and (({stop_temp} := {stop}) or True)"
                    f" and {text_temp}[_builtin_max(0, {start_temp}):"
                    f"_builtin_min(len({text_temp}), {stop_temp})])"
                    f' or "")'
                )

        if func_name in STRING_AFFIX_FAST_PATH_BUILTINS and len(call_args) == 2:
            text_expr = call_args[0].value
            affix_expr = call_args[1].value
            if is_string_type(text_expr) and is_string_type(affix_expr):
                all_simple = is_simple_fast_path_expr(
                    text_expr
                ) and is_simple_fast_path_expr(affix_expr)
                if not all_simple and self._in_comprehension_iterable:
                    return None
                text = self._compile_expr(text_expr)
                affix = self._compile_expr(affix_expr)
                method = "startswith" if func_name == "starts_with" else "endswith"
                if all_simple:
                    return f"{text}.{method}({affix})"
                text_temp = self._fresh_temp()
                affix_temp = self._fresh_temp()
                return (
                    f"(((({text_temp} := {text}) or True)"
                    f" and (({affix_temp} := {affix}) or True)"
                    f" and {text_temp}.{method}({affix_temp})))"
                )

        if func_name == APPEND_FAST_PATH_BUILTIN and len(call_args) == 2:
            list_expr = call_args[0].value
            item_expr = call_args[1].value
            if is_list_type(list_expr):
                all_simple = is_simple_fast_path_expr(
                    list_expr
                ) and is_simple_fast_path_expr(item_expr)
                if not all_simple and self._in_comprehension_iterable:
                    return None
                list_value = self._compile_expr(list_expr)
                item_value = self._compile_call_argument(item_expr)
                if all_simple:
                    return (
                        f"(({list_value} + [{item_value}])"
                        f" if len({list_value}) + 1 <= _MAX_COLLECTION_SIZE"
                        f" else _list_size_exceeded(len({list_value}) + 1))"
                    )
                list_temp = self._fresh_temp()
                item_temp = self._fresh_temp()
                return (
                    f"(((({list_temp} := {list_value}) or True)"
                    f" and (({item_temp} := {item_value}) or True)"
                    f" and len({list_temp}) + 1 <= _MAX_COLLECTION_SIZE"
                    f" and ({list_temp} + [{item_temp}]))"
                    f" or _list_size_exceeded(len({list_temp}) + 1))"
                )

        return None

    def _reorder_args_for_compile(
        self, call_args: list[CallArg], param_names: list[str]
    ) -> list[CallArg]:
        """Reorder call arguments to match parameter order for compilation."""
        result: list[CallArg | None] = [None] * len(param_names)
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            if arg.name is not None:
                # Named argument
                if arg.name in param_names:
                    pos = param_names.index(arg.name)
                    result[pos] = arg
                    used_positions.add(pos)
                else:
                    raise ValueError(f"Unknown parameter name: {arg.name}")
            else:
                # Positional argument
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index < len(param_names):
                    result[positional_index] = arg
                    used_positions.add(positional_index)
                    positional_index += 1

        # Return only non-None args in order
        return [arg for arg in result if arg is not None]

    def _compile_pipeline(self, expr: Pipeline) -> str:
        """Compile a pipeline expression."""
        if _awaits_directly(
            part for s in expr.stages for part in (s.function, *s.arguments)
        ):
            # _bind_match_value puts what is piped into such a stage in a
            # position where Python rejects assignment expressions.
            self._in_comprehension_iterable += 1
            try:
                return self._compile_pipeline_stages(expr)
            finally:
                self._in_comprehension_iterable -= 1
        return self._compile_pipeline_stages(expr)

    def _compile_pipeline_stages(self, expr: Pipeline) -> str:
        current_expr: Expression | None = expr.initial
        current = self._compile_expr(expr.initial)

        for stage in expr.stages:
            current_temp = self._fresh_temp()
            if stage._call is not None:
                current = self._bind_match_value(
                    current_temp,
                    current,
                    self._compile_stage_call(stage._call, current_temp),
                    _awaits_directly(stage.arguments),
                )
                current_expr = None
                continue
            func = self._compile_callee(stage.function)
            piped = self._snapshot_call_value(current_temp, current_expr)
            promotions = stage._piped_promotions

            # Build arguments, handling placeholders
            args: list[str] = []
            placeholder_found = False

            for arg_expr in stage.arguments:
                if isinstance(arg_expr, PlaceholderExpr):
                    promotion = promotions.get(len(args))
                    args.append(self._promote_to_float_shape(piped, promotion))
                    placeholder_found = True
                else:
                    args.append(self._compile_call_argument(arg_expr))

            if not placeholder_found:
                args.insert(0, self._promote_to_float_shape(piped, promotions.get(0)))

            arg_str = ", ".join(args)
            self._trace_candidate(
                self._trace_callee(func), stage.location or expr.location
            )
            self._trace_indirect_call(stage.function, stage.location or expr.location)
            result = self._promote_trait_result(f"{func}({arg_str})", stage.function)
            if stage is not expr.stages[-1]:
                result = self._run_async_once(stage, result)
            current = self._bind_match_value(
                current_temp,
                current,
                result,
                _awaits_directly([stage.function, *stage.arguments]),
            )

            current_expr = None

        return current

    def _compile_lambda(self, expr: LambdaExpr) -> str:
        """Compile a lambda expression."""
        captured_loop_vars = self._captured_loop_vars_in_lambda(expr)
        if captured_loop_vars:
            capture_names = {name: self._fresh_temp() for name in captured_loop_vars}
            factory_name = self._fresh_temp()
            capture_values = []
            overrides = {}
            for name, alias in capture_names.items():
                resolved = self._compiled_identifier_name(name)
                if resolved.endswith("[0]"):
                    capture_values.append(resolved[:-3])
                    overrides[name] = f"{alias}[0]"
                else:
                    capture_values.append(resolved)
                    overrides[name] = alias
            capture_params = ", ".join(capture_names.values())
            self._writeln(f"def {factory_name}({capture_params}):")
            self._indent()
            with self._with_name_overrides(overrides):
                lambda_value = self._compile_lambda_direct(expr)
                self._writeln(f"return {lambda_value}")
            self._dedent()
            return f"{factory_name}({', '.join(capture_values)})"

        return self._compile_lambda_direct(expr)

    def _compile_lambda_direct(self, expr: LambdaExpr) -> str:
        """Compile a lambda without adding loop-capture wrappers."""
        params = ", ".join(self._mangle_name(p.name) for p in expr.params)

        uses_propagate = self._uses_propagate(expr)
        if expr.block_body is not None or uses_propagate:
            referenced: set[str] = set()
            outer_names = {name for scope in self._name_overrides for name in scope}
            self._collect_loop_var_refs_in_statements(
                expr.block_body or [],
                {param.name for param in expr.params},
                referenced,
                outer_names,
            )
            nonlocals = sorted(
                {
                    resolved
                    for name in referenced
                    if (resolved := self._compiled_identifier_name(name)).isidentifier()
                }
            )
            func_name = self._fresh_temp()
            self._writeln(f"def {func_name}({params}):")
            self._indent()
            if nonlocals:
                # Geno assignment resolves an existing outer mutable binding;
                # Python otherwise creates an uninitialized lambda-local name.
                self._writeln(f"nonlocal {', '.join(nonlocals)}")
            if uses_propagate:
                self._writeln("try:")
                self._indent()
            with self._with_shadowed_bindings([p.name for p in expr.params]):
                if expr.block_body is None:
                    assert expr.body is not None
                    body = self._promote_expr_to_expected_float(
                        self._compile_expr(expr.body),
                        getattr(expr.body, "_expected_runtime_type", None),
                        expr.body,
                    )
                    self._writeln(f"return {body}")
                elif not expr.block_body:
                    self._writeln("pass")
                else:
                    # A block lambda compiles to a nested `def`, which is a
                    # real Python scope, so its body starts a fresh stack.
                    with self._function_scope(
                        (p.name for p in expr.params), expr.block_body
                    ):
                        for stmt in expr.block_body:
                            self._compile_statement(stmt)
            if uses_propagate:
                self._dedent()
                temporary = self._fresh_temp()
                self._writeln(f"except _PropagateReturn as {temporary}:")
                self._indent()
                self._writeln(f"return {temporary}.value")
                self._dedent()
            self._dedent()
            return cast(str, func_name)
        else:
            assert expr.body is not None
            outer_output = self.output
            self.output = StringIO()
            self._indent()
            try:
                with self._function_scope(p.name for p in expr.params):
                    body = self._promote_expr_to_expected_float(
                        self._compile_expr(expr.body),
                        getattr(expr.body, "_expected_runtime_type", None),
                        expr.body,
                    )
                statements = self.output.getvalue()
            finally:
                self._dedent()
                self.output = outer_output
            if statements:
                # Nested block lambdas emit definitions. Keep those definitions
                # inside the function that binds the expression's parameters.
                func_name = self._fresh_temp()
                self._writeln(f"def {func_name}({params}):")
                self._write(statements)
                self._indent()
                self._writeln(f"return {body}")
                self._dedent()
                return cast(str, func_name)
            return f"(lambda {params}: {body})"

    def _compile_field_default_call(
        self, scope: str, constructor: str, field_name: str
    ) -> str:
        return f"_GENO_FIELD_DEFAULTS[{(scope, constructor, field_name)!r}]()"

    def _compile_constructor_call(self, expr: ConstructorCall) -> str:
        """Compile a constructor call."""
        if expr.constructor == "None":
            return "None_"

        reordered = self._compile_named_constructor_call(expr)
        if reordered is not None:
            names, values, call = reordered
            if not names:
                return call
            return f"(lambda {', '.join(names)}: {call})({', '.join(values)})"
        args = ", ".join(map(self._compile_stored_value, expr.arguments))
        return f"{self._mangle_name(expr.constructor)}({args})"

    def _compile_fstring_expr(self, expr: FStringExpr) -> str:
        """Check each interpolation before evaluating the next or joining."""
        builder = self._fresh_temp()
        is_async = _awaits_directly(expr.parts)
        operations = []
        for part in expr.parts:
            if isinstance(part, str):
                compiled = self._emit_python_string_literal(part)
                operations.append(f"{builder}.append({compiled})")
            else:
                operations.append(f"{builder}.append_value({self._compile_expr(part)})")
        operations.append(builder if is_async else f"{builder}.finish()")
        # A single-item comprehension scopes the builder without a walrus,
        # which Python forbids in another comprehension's iterable. Unlike a
        # lambda, its body can await in an async function. The flat tuple also
        # avoids the AST depth of chaining a call for every interpolation.
        result = (
            "[("
            + ", ".join(operations)
            + f",)[-1] for {builder} in (_GenoFString(),)][0]"
        )
        if is_async:
            # As _expose_await does for the other async comprehensions.
            return f"(await ({result}).finish_async())"
        return result

    # ``_compile_with_expr`` lives on ``BaseCompiler``; Python's
    # emission goes through ``_with_expr_emit`` below.  #622 slice.

    def _with_expr_emit(
        self, target: str, updates: list[tuple[str, str]], awaits: bool = False
    ) -> str:
        updates_str = ", ".join(f"{name}={value}" for name, value in updates)
        return f"_dataclasses_replace({target}, {updates_str})"

    _branch_chain = ("[]", "{0}.append({1})", "{0}[-1]", "and", "or", "_geno_panic")

    def _compile_match_expr(self, expr: MatchExpr) -> str:
        """Compile a match expression (inline)."""
        match_result = self._compile_branch_chain(expr)
        if match_result is None:
            awaits_arms = _awaits_directly(expr.arms)
            scrutinee = (
                self._compile_comprehension_iterable(expr.scrutinee)
                if awaits_arms
                else self._compile_expr(expr.scrutinee)
            )
            match_var = self._fresh_temp()
            branches = [
                self._compile_match_arm(arm, match_var, awaits_arms)
                for arm in expr.arms
            ]

            # Build nested ternary. The fallback must be a valid Python expression
            # that raises at runtime — a trailing `# no match` comment turns the
            # surrounding ternary into a truncated line and produces a SyntaxError
            # (see issue #657).
            result = '_geno_panic("Non-exhaustive match expression")'
            for cond, body in reversed(branches):
                result = f"({body} if {cond} else {result})"
            match_result = self._bind_match_value(
                match_var, scrutinee, result, awaits_arms
            )
        return self._promote_expr_to_expected_float(
            match_result, getattr(expr, "_resolved_type", None)
        )

    def _compile_match_arm(
        self, arm: MatchArm, match_var: str, awaits_arms: bool
    ) -> tuple[str, str]:
        """The test and the value of one arm of a match expression."""
        cond, bindings = self._compile_pattern_condition(arm.pattern, match_var)

        if len(arm.body) != 1 or not isinstance(arm.body[0], ReturnStatement):
            raise CompileError(
                "MatchExpr arm body must be exactly one return statement"
            )

        return_stmt = arm.body[0]
        bound_names = {
            name: self._mangle_name(name)
            for name in sorted(self._pattern_bound_names(arm.pattern))
        }
        with self._expression_scope(bound_names):
            body_expr = self._compile_expr(return_stmt.value)
        awaits_body = awaits_arms and _awaits_directly(arm.body)
        for var_name, var_expr in reversed(bindings):
            body_expr = self._bind_match_value(
                var_name, var_expr, body_expr, awaits_body
            )

        if arm.guard is not None:
            with self._expression_scope(bound_names):
                guard_code = self._compile_expr(arm.guard)
            if bindings:
                # Need bindings available for guard evaluation too
                guard_with_bindings = guard_code
                awaits_guard = awaits_arms and _awaits_directly([arm.guard])
                for var_name, var_expr in reversed(bindings):
                    guard_with_bindings = self._bind_match_value(
                        var_name, var_expr, guard_with_bindings, awaits_guard
                    )
                cond = f"{cond} and {guard_with_bindings}"
            else:
                cond = f"{cond} and {guard_code}"

        return cond, body_expr

    @staticmethod
    def _bind_match_value(name: str, value: str, body: str, awaits: bool) -> str:
        if awaits:
            # A one-item async generator binds the value in its own scope
            # and allows await in the body. Advance it to its only value.
            return f"(await ({body} for {name} in ({value},)).asend(None))"
        return f"(lambda {name}: {body})({value})"


# =============================================================================
# Convenience Functions
# =============================================================================


def compile_to_python(
    source: str,
    filename: str = "<stdin>",
    typecheck: bool = True,
    target_profile: Optional["TargetProfile"] = None,
) -> str:
    """
    Compile Geno source code to Python.

    Args:
        source: Geno source code
        filename: Filename for error messages
        typecheck: Whether to run typechecker (default True)
        target_profile: Optional target profile for availability checks

    Returns:
        Python source code
    """
    from .lexer import Lexer
    from .parser import Parser
    from .target_profile import TargetProfile
    from .typechecker import TypeChecker

    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()

    parser = Parser(tokens, source)
    program = parser.parse_program()

    # Type check by default (matches CLI behavior)
    if typecheck:
        profile = target_profile or TargetProfile.load("python-cli")
        checker = TypeChecker(target_profile=profile)
        checker.check_program(program)

    compiler = Compiler()
    return compiler.compile(program)


def _drop_source_prefix(source: str, lineno: int, col_offset: int) -> str:
    """Return ``source`` after the AST node ending at ``lineno``/``col_offset``."""
    if lineno <= 0:
        return source

    lines = source.splitlines(keepends=True)
    if lineno > len(lines):
        return ""

    line = lines[lineno - 1]
    remainder = line[col_offset:]
    while remainder.startswith((" ", "\t", ";")):
        remainder = remainder[1:]
    lines[lineno - 1] = remainder
    return "".join(lines[lineno - 1 :])


# Line windows probed before falling back to a full parse in
# _strip_leading_docstring_and_imports. The leading docstring/import block
# of the ~4k-line runtime prelude sits in its first few dozen lines, but a
# full ast.parse of the whole text cost ~20-30 ms on every CLI invocation.
_STRIP_PROBE_LINE_WINDOWS = (160, 800)


def _line_window(source: str, line_count: int) -> str | None:
    """First *line_count* lines of *source*, or None if it has no more."""
    end = -1
    for _ in range(line_count):
        end = source.find("\n", end + 1)
        if end == -1:
            return None
    return source[: end + 1]


def _has_top_level_non_import(tree: ast.Module) -> bool:
    body = tree.body
    start = 0
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        start = 1
    return any(
        not isinstance(node, (ast.Import, ast.ImportFrom)) for node in body[start:]
    )


def _strip_using_tree(source: str, tree: ast.Module) -> str:
    """Strip the leading docstring/import block located by *tree*."""
    body = list(tree.body)
    skipped_docstring = False
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
        skipped_docstring = True

    first_body_idx = 0
    for idx, node in enumerate(body):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            first_body_idx = idx
            break
    else:
        return ""

    skipped = body[:first_body_idx]
    if skipped:
        last_skipped = skipped[-1]
    elif skipped_docstring:
        last_skipped = tree.body[0]
    else:
        return source

    end_lineno = getattr(last_skipped, "end_lineno", None)
    end_col_offset = getattr(last_skipped, "end_col_offset", None)
    if end_lineno is None or end_col_offset is None:
        return source
    return _drop_source_prefix(source, end_lineno, end_col_offset)


def _strip_leading_docstring_and_imports(source: str) -> str:
    """Drop leading module docstring/import nodes without line-based scanning.

    The result depends only on the leading docstring/import nodes and the
    existence of a first non-import statement, so a small line window is
    parsed first: a window that parses and contains a top-level non-import
    statement fully determines the answer. Windows that cut a statement in
    half fail to parse (parenthesised multi-line imports included) and
    widen; anything inconclusive falls back to the exact full parse.
    """
    for window in _STRIP_PROBE_LINE_WINDOWS:
        prefix = _line_window(source, window)
        if prefix is None:
            break  # source fits inside the window; the full parse is cheap
        try:
            tree = ast.parse(prefix)
        except SyntaxError:
            continue
        if _has_top_level_non_import(tree):
            return _strip_using_tree(source, tree)

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    return _strip_using_tree(source, tree)


def _compiled_runtime_sections(python_code: str) -> tuple[str, str] | None:
    """Return the compiler-owned runtime prelude and generated body, if present."""
    if python_code.startswith(RUNTIME_PRELUDE):
        return RUNTIME_PRELUDE, python_code[len(RUNTIME_PRELUDE) :]
    return None


@lru_cache(maxsize=4)
def _stripped_prelude_for(prelude: str) -> str:
    """Strip a prelude's docstring/import prefix (memoized by text).

    The cache exists because the strip requires an ast.parse of the ~4k-line
    runtime prelude, which CLI runs would otherwise repeat several times per
    invocation. Keying by the text keeps it correct if RUNTIME_PRELUDE is
    replaced (tests monkeypatch it).
    """
    return _strip_leading_docstring_and_imports(prelude)


def _stripped_runtime_prelude() -> str:
    """Return the compiler-owned runtime prelude as seen by the process worker."""
    return _stripped_prelude_for(RUNTIME_PRELUDE)


@lru_cache(maxsize=4)
def _line_count_for(text: str) -> int:
    """Line count of *text* (memoized for the stripped runtime prelude)."""
    return len(text.splitlines())


def _strip_runtime_prelude_imports(python_code: str) -> str:
    """Drop the generated prelude's leading docstring/import block.

    Sandboxed compiled execution pre-injects the runtime symbols the prelude
    needs. Keeping the generated imports would route back through the sandbox's
    import gate and break otherwise safe compiled execution.
    """
    sections = _compiled_runtime_sections(python_code)
    if sections is None:
        return _strip_leading_docstring_and_imports(python_code)

    _prelude, body = sections
    return _stripped_runtime_prelude() + body


def _trusted_runtime_prelude_line_count(python_code: str) -> int:
    """Return the line count of the trusted runtime-support prefix.

    ``python_code`` should already have had leading runtime imports stripped so
    its line numbers match the process worker's AST parse.  If the code does
    not structurally start with the compiler-owned runtime prelude, fail closed
    by trusting no prefix.
    """
    stripped_prelude = _stripped_runtime_prelude()
    if stripped_prelude and python_code.startswith(stripped_prelude):
        return _line_count_for(stripped_prelude)
    return 0


def _compiled_runtime_capability_assignment(
    capabilities: Collection[str] | None,
) -> str:
    """Return code that grants explicit caps to embedded compiled runtime code."""
    caps = sorted(set(capabilities or ()))
    if caps:
        values = ", ".join(repr(cap) for cap in caps)
        if len(caps) == 1:
            values += ","
        caps_literal = f"{{{values}}}"
    else:
        caps_literal = "set()"
    return f"\n\n_GENO_CAPS = {caps_literal}\n_GENO_CAPS_FROM_ARGV = False\n"


def _insert_compiled_runtime_capability_assignment(
    python_code: str,
    capabilities: Collection[str] | None,
) -> str:
    """Install explicit runtime caps before generated compiled program code."""
    assignment = _compiled_runtime_capability_assignment(capabilities)
    sections = _compiled_runtime_sections(python_code)
    if sections is not None:
        prelude, body = sections
        return prelude + assignment + body

    stripped_prelude = _stripped_runtime_prelude()
    if stripped_prelude and python_code.startswith(stripped_prelude):
        return stripped_prelude + assignment + python_code[len(stripped_prelude) :]
    return assignment + python_code


def _compiled_main_guard_opening(*, is_async: bool, main_name: str = "main") -> str:
    """Return the guard's opening, through the call to ``main``.

    Everything that varies with the entrypoint's declared result sits after
    this, so the consumers that rewrite the guard can find it by this stable
    prefix. Matching the whole block instead would make adding a result kind
    turn their `.replace()` into a silent no-op -- the guard would survive into
    code exec'd under a different ``__name__``, where it never runs, and the
    result would go missing rather than an error being raised.
    """
    call = f"asyncio.run({main_name}())" if is_async else f"{main_name}()"
    lines = ["\n\nif __name__ == '__main__':\n"]
    lines.append("    if not _geno_check_arguments():\n        raise SystemExit(2)\n")
    if is_async:
        lines.append("    import asyncio\n")
    lines.append(_STANDALONE_DEEP_RUNNER)
    lines.append("    try:\n")
    lines.append(f"        result = _geno_run_deep(lambda: {call})\n")
    lines.append(_STANDALONE_FAILURE_HANDLER)
    return "".join(lines)


# Proposal 0018: an uncaught failure prints the Geno report, mapped through
# the program's trace table, instead of a host traceback, and exits 1 as an
# uncaught exception did. `GENO_TRACEBACK=host` also prints the host
# traceback, for debugging Geno itself. SystemExit passes through unchanged,
# and Ctrl+C ends the process by the signal, as geno/exit_status.py's
# end_by_interrupt does for `geno run`.
_STANDALONE_FAILURE_HANDLER = """\
    except KeyboardInterrupt:
        import os
        import signal
        try:
            _geno_flush_output()
        finally:
            if os.name == "posix":
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                os.kill(os.getpid(), signal.SIGINT)
            raise SystemExit(130)
    except Exception as _geno_uncaught:
        import sys
        try:
            _geno_flush_output()
        finally:
            _geno_report_uncaught(
                _geno_uncaught, _GENO_TRACE, _geno_trace_anchor, sys.stderr
            )
        raise SystemExit(1)
"""


# A standalone program allows the default Geno call depth (proposal 0011): a
# compiled call is one Python frame, as in the process sandbox. Before Python
# 3.12 each frame can also spend C stack, so `main` then runs on a thread
# whose stack holds that many (execution_limits.call_with_recursion_room;
# a standalone artifact must not import geno).
#
# asyncio.run replaces the default SIGINT handler, and only that one, with a
# handler that cancels its task, which Geno code never notices: the first
# Ctrl+C would do nothing. The runner puts an equal handler in its place.
#
# An `Async` that nothing awaits is legal and never runs (docs/spec/v0.7.md
# 6.9.1), so Python's warning about it is not for the user of a Geno program.
_STANDALONE_RECURSION_FRAMES = DEFAULT_MAX_RECURSION_DEPTH * 6 + 100
_STANDALONE_DEEP_RUNNER = f"""\
    def _geno_run_deep(body):
        global _geno_stdout
        import signal
        import sys
        import warnings
        _geno_stdout = sys.stdout
        warnings.filterwarnings("ignore", "coroutine .* was never awaited")
        interrupt = signal.default_int_handler
        if signal.getsignal(signal.SIGINT) is interrupt:
            signal.signal(signal.SIGINT, lambda *args: interrupt(*args))
        sys.setrecursionlimit({_STANDALONE_RECURSION_FRAMES})
        if sys.version_info >= (3, 12):
            return body()
        import threading
        outcome = []
        def run():
            try:
                outcome.append((True, body()))
            except BaseException as exc:
                outcome.append((False, exc))
        threading.stack_size({_STANDALONE_RECURSION_FRAMES * 2048})
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join()
        succeeded, value = outcome[0]
        if not succeeded:
            raise value
        return value
"""


def _python_tuple(items: Iterable[str]) -> str:
    """A Python tuple display of the expressions *items*."""
    parts = list(items)
    if len(parts) == 1:
        return f"({parts[0]},)"
    return f"({', '.join(parts)})"


def _compiled_main_guard(
    *,
    is_async: bool,
    main_name: str = "main",
    kind: EntrypointResultKind = EntrypointResultKind.OTHER,
) -> str:
    """Return the ``__main__`` guard emitted after a compiled program.

    Emitters and the consumers that rewrite this block share this one
    definition, through ``_compiled_main_guard_opening``.
    """
    opening = _compiled_main_guard_opening(is_async=is_async, main_name=main_name)
    if kind.is_result:
        # Proposal 0009: an `Err` is reported on stderr with status 1, after
        # the program's own output, and an `Ok` is then handled by its kind.
        opening += (
            "    if isinstance(result, Err):\n"
            "        import sys\n"
            "        try:\n"
            "            _geno_flush_output()\n"
            "        finally:\n"
            '            print("Error: " + _geno_format(result.error), file=sys.stderr)\n'
            "        raise SystemExit(1)\n"
            "    result = result.value\n"
        )
        kind = kind.ok_kind
    if kind is EntrypointResultKind.INT:
        # docs/spec/v0.5.md 4.1.1: an `Int` result is the process's status, not
        # its output, so it is never displayed. `geno/exit_status.py` holds the
        # one definition of the modulo, but a standalone artifact must not
        # import geno, so the expression is inlined here; Python's `%` floors,
        # which is exactly what that module documents, so a negative result
        # normalizes the same way in both places.
        return (
            opening
            + "    _geno_flush_output()\n"
            + "    raise SystemExit(result % 256)\n"
        )
    # `Unit` already arrives as `None` and so prints nothing, which is the
    # behaviour the specification asks for; every other kind keeps its display.
    return (
        opening
        + "    if result is not None:\n"
        + "        _geno_write_output(_geno_format(result))\n"
        + "    _geno_flush_output()\n"
    )


def _compiled_main_result_capture(
    is_async: bool,
    *,
    allow_missing_main: bool = False,
    main_name: str = "main",
) -> str:
    if not allow_missing_main:
        direct = f"_geno_run_async({main_name}())" if is_async else f"{main_name}()"
        return f"\n\n__result__ = {direct}\n"
    # Guard ONLY the entrypoint name lookup.  Wrapping the call itself would
    # swallow every NameError raised inside the program -- including ones the
    # runtime prelude causes by naming a builtin the sandbox does not provide,
    # which silently truncated execution and still exited 0.
    call = "_geno_run_async(_geno_entry_fn())" if is_async else "_geno_entry_fn()"
    return (
        "\n\ntry:\n"
        f"    _geno_entry_fn = {main_name}\n"
        "except NameError:\n"
        "    _geno_entry_fn = None\n"
        "if _geno_entry_fn is not None:\n"
        f"    __result__ = {call}\n"
    )


def compile_and_exec(
    source: str,
    filename: str = "<stdin>",
    typecheck: bool = True,
    sandboxed: bool = True,
    timeout: float | None = 30.0,
    capabilities: Collection[str] | None = None,
) -> dict:
    """
    Compile Geno source to Python and execute it.

    This is a build-time / trusted-caller convenience.  For untrusted code,
    use ``geno.api.run()`` which enforces cooperative timeouts via the
    in-process interpreter, or the hosted server which adds a wall-clock
    budget via a process pool.

    Args:
        source: Geno source code
        filename: Filename for error messages
        typecheck: Whether to run typechecker (default True)
        sandboxed: Whether to run in sandbox mode (default True)
        timeout: Execution timeout in seconds (default 30).  When set and
                 *sandboxed* is True, execution is routed through
                 :class:`~geno.sandbox.ProcessSandbox` for hard timeout
                 enforcement.  The return dict will only contain
                 ``__result__`` and ``__output__`` (not full globals).
                 Pass ``None`` to exec in-process with no timeout
                 (returns full globals dict).
        capabilities: Capability names to grant to compiled runtime helpers.
                      ``None`` means no grants.

    Returns:
        Dictionary of global variables from execution.
        When *timeout* is not None, only ``__result__`` and ``__output__``
        are populated.

    Note:
        When sandboxed=True, dangerous operations (eval, exec, open, etc.)
        are blocked. The sandbox is enforced BEFORE execution to prevent
        escape attempts during initialization.

        With ``sandboxed=True`` and a non-None ``timeout``, if the sandbox
        worker's result channel is lost (it exits 0 without emitting a
        parseable result) or the parent fails to read the worker's stdout or
        stderr, ``geno.sandbox.SandboxError`` propagates out of this function
        rather than the usual ``RuntimeError``. ``SandboxError``
        does not subclass ``RuntimeError``, so callers that catch execution
        failures should catch both (or ``SandboxError``'s common base).
    """
    python_code = compile_to_python(source, filename, typecheck=typecheck)

    if sandboxed:
        if timeout is not None:
            # Use ProcessSandbox for hard timeout enforcement (can kill
            # runaway processes).  The worker pre-injects the runtime
            # prelude symbols, so strip the generated import block first.
            from .sandbox import ProcessSandbox, ProcessSandboxConfig

            exec_code = _strip_runtime_prelude_imports(python_code)
            trusted_prelude_line_count = _trusted_runtime_prelude_line_count(exec_code)
            # Replace the __name__ guard with a direct __result__
            # assignment so the process sandbox captures the return value.
            # Match the guard's opening, not the whole block: its tail varies
            # with the entrypoint's declared result, and the guard is always
            # the last thing an emitter writes, so replacing from the opening
            # to the end of the module is both sufficient and kind-agnostic.
            for guard_is_async in (True, False):
                guard_opening = _compiled_main_guard_opening(is_async=guard_is_async)
                guard_at = exec_code.find(guard_opening)
                if guard_at != -1:
                    exec_code = exec_code[:guard_at] + _compiled_main_result_capture(
                        is_async=guard_is_async
                    )
                    break

            process_config = ProcessSandboxConfig(
                timeout=timeout,
                strict=False,
                compiled_runtime_prelude=True,
                trusted_prelude_line_count=trusted_prelude_line_count,
            )
            sandbox = ProcessSandbox(process_config)
            result, output, error = sandbox._execute_compiler_output(
                exec_code, capabilities=capabilities
            )

            if error is not None:
                raise RuntimeError(error)

            return {"__result__": result, "__output__": output}
        else:
            # Trusted-caller path: exec in-process with no timeout.
            # Returns the full globals dict so callers can inspect
            # compiled functions by name.
            import codecs as _runtime_codecs
            import math
            import posixpath as _runtime_posixpath
            import random as _runtime_random
            import re as _re
            import time as _runtime_time
            from copy import deepcopy
            from dataclasses import dataclass
            from dataclasses import fields as _dataclasses_fields
            from dataclasses import replace as _dataclasses_replace
            from typing import Any, Callable, Generic, TypeVar, Union
            from typing import Optional as Opt

            from .sandbox import SandboxConfig, create_safe_globals

            output_buffer: list[str] = []
            config = SandboxConfig(timeout=None, allow_print=True)
            globals_dict = create_safe_globals(config, output_buffer)

            # Pre-inject modules required by the runtime prelude so it
            # doesn't need __import__ (which is blocked by the sandbox)
            # Inject __build_class__ for the runtime prelude's @dataclass
            # class definitions.  This is NOT in SAFE_BUILTINS (to prevent
            # user-authored class definitions in the thread sandbox) but is
            # needed here for compiler-generated code.
            _build_class = (
                __builtins__["__build_class__"]
                if isinstance(__builtins__, dict)
                else __builtins__.__build_class__
            )
            globals_dict["__builtins__"]["__build_class__"] = _build_class

            globals_dict.update(
                {
                    "dataclass": dataclass,
                    "Any": Any,
                    "Callable": Callable,
                    "TypeVar": TypeVar,
                    "Generic": Generic,
                    "Optional": Opt,
                    "Union": Union,
                    "deepcopy": deepcopy,
                    "math": math,
                    "_runtime_codecs": _runtime_codecs,
                    "_runtime_posixpath": _runtime_posixpath,
                    "_runtime_random": _runtime_random,
                    "_runtime_time": _runtime_time,
                    "cmp_to_key": __import__("functools").cmp_to_key,
                    "_dataclasses_fields": _dataclasses_fields,
                    "_dataclasses_replace": _dataclasses_replace,
                    "_re": _re,
                    # Configurable limits picked up by the runtime prelude
                    "_GENO_MAX_COLLECTION_SIZE": config.max_collection_size,
                }
            )

            python_code = _strip_runtime_prelude_imports(python_code)
            python_code = _insert_compiled_runtime_capability_assignment(
                python_code, capabilities
            )

            # Python 3.9's dataclasses._is_type does
            #   sys.modules.get(cls.__module__).__dict__
            # Classes created via exec() get __module__ = '__sandbox__' from
            # the globals dict, but that name is not in sys.modules.
            # Register a fake module so the lookup doesn't fail on None.
            import sys as _sys
            import types as _types_mod

            _sandbox_mod_name = globals_dict.get("__name__", "__sandbox__")
            _fake_mod = _types_mod.ModuleType(_sandbox_mod_name)
            _fake_mod.__dict__.update(globals_dict)
            _sys.modules[_sandbox_mod_name] = _fake_mod
            try:
                exec(python_code, globals_dict)  # nosec B102
                globals_dict["_GENO_CAPS"] = set(capabilities or ())
                return cast(dict[Any, Any], globals_dict)
            finally:
                _sys.modules.pop(_sandbox_mod_name, None)
    else:
        # Unsafe mode - no sandbox
        unsafe_globals: dict = {}
        python_code = _insert_compiled_runtime_capability_assignment(
            python_code, capabilities
        )
        exec(python_code, unsafe_globals)  # nosec B102
        unsafe_globals["_GENO_CAPS"] = set(capabilities or ())
        return unsafe_globals
