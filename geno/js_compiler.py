"""
Geno JavaScript Compiler
============================

Compiles Geno source code to JavaScript.
"""

import base64 as _base64
import html as _html
import json as _json
import re as _re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from io import StringIO
from typing import TYPE_CHECKING, Any, Optional, Tuple, Union, cast

from ._backend_fastpath import (
    APPEND_FAST_PATH_BUILTIN,
    LENGTH_FAST_PATH_BUILTIN,
    STRING_AFFIX_FAST_PATH_BUILTINS,
    STRING_CHAR_AT_FAST_PATH_BUILTIN,
    SUBSTRING_FAST_PATH_BUILTINS,
    has_len_fast_path,
    is_list_type,
    is_nan_free_structure,
    is_simple_fast_path_expr,
    is_string_type,
)
from ._definition_index import collect_definitions
from ._js_generics import (
    SpecializationPlan,
    outgrows_instances,
    plan_specializations,
    substitute_type_params,
)
from ._module_names import Symbol, TypeSymbol, resolve_module_names
from .ast_nodes import (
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
    Parameter,
    Pattern,
    PatternDestructureStatement,
    Pipeline,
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
from .entrypoint import (
    EntrypointResultKind,
    _awaits_directly,
    classify_entrypoint_result,
    is_async_execution_form,
    visible_type_aliases,
)
from .extern import js_binding
from .format_spec import FormatSpecError, parse_format_spec
from .parser_patterns import pattern_bound_names

if TYPE_CHECKING:
    from .target_profile import TargetProfile
from .ast_nodes import EnsuresClause, RequiresClause
from .ast_nodes import (
    FunctionType as ASTFunctionType,
)
from .base_compiler import (
    _HOST_ENTRY_NAMES,
    TEST_REGISTRY_NAME,
    BackendCompileError,
    BaseCompiler,
    top_level_runtime_shadows,
    unrepresentable_field,
)
from .builtin_registry import (
    all_builtin_names,
    js_backend_builtin_helper_names,
    js_backend_builtin_name_map,
)
from .capabilities import ISOLATED_HOST_PRIVATE_NAMES
from .copy_elision import CopyElisionPlan
from .host_names import HOST_NAME_SUFFIX, geno_runtime_names
from .js_runtime_prelude import JS_RUNTIME_PRELUDE
from .manifest import validate_module_name
from .project_graph import module_display_name
from .runtime_report import (
    TRACE_ANY_MARKER,
    TRACE_AWAIT_KEY,
    TRACE_CALL_KEY,
    TRACE_TABLE_PLACEHOLDER,
    TraceRecorder,
)
from .tail_calls import TailCallPlan, plan_tail_calls
from .tokens import SourceLocation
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
    map_type,
)

# ---------------------------------------------------------------------------
# Prelude section-based tree-shaking
# ---------------------------------------------------------------------------

# Each section is delimited by "// ===" headers in the JS prelude.
# A section is included if any of its defined names are referenced.

_PRELUDE_SECTIONS: list | None = None  # list of (names, source)
_PRELUDE_ALL_NAMES: set | None = None
_PRELUDE_SECTION_DEPS: list | None = None  # list of set of dependency names
_PRELUDE_NAME_TO_SECTIONS: dict[str, tuple[int, ...]] | None = None
_PRELUDE_SECTION_CLOSURES: list[frozenset[int]] | None = None
_PRELUDE_IDENTIFIER_RE = _re.compile(r"\b[A-Za-z_]\w*\b")
_PRELUDE_NAME_DEF_RE = _re.compile(
    r"^(?:(?:async\s+)?function\s+(\w+)|class\s+(\w+)|(?:const|let|var)\s+(\w+)\s*=)"
)
_MAX_SAFE_JS_INT = 9_007_199_254_740_991

# Ends the runtime in every build, as the Python prelude's last lines do.
_JS_GENERATED_CODE_MARKER = f"""\
// {"=" * 77}
// Generated Code Follows
// {"=" * 77}
"""

# Proposal 0018: a Node entry build starts its user code with an anchor
# function and the runtime trace table (geno/runtime_report.py documents the
# format). The anchor's definition line is the table's host line 0; the
# prelude's reporter reads both only when a failure escapes `main`.
_JS_TRACE_ANCHOR_LINES = (
    "function _genoTraceAnchor() { return new Error(); }\n"
    f"const _GENO_TRACE = {TRACE_TABLE_PLACEHOLDER};\n"
)
# The host callee a compiled call names: a plain identifier, or a module
# function reached through its namespace object.
_JS_TRACE_CALLEE = _re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*\Z")
_JS_TRACE_MODULE_CALLEE = _re.compile(
    r"get_field\([A-Za-z_$][A-Za-z0-9_$]*, '([A-Za-z_$][A-Za-z0-9_$]*)'\)\Z"
)
_JS_TRACE_LEADING_HELPER = _re.compile(r"([A-Za-z_$][A-Za-z0-9_$]*)\(")
# Every literal goes through this guard, so it names no call site worth a
# candidate (a failure in it maps to its statement).
_JS_TRACE_UNRECORDED_HELPERS = frozenset({"_checkCollectionSize"})

# Sections whose names should always be included
_CORE_NAMES = (
    frozenset(
        {
            "_checkCollectionSize",
            "_checkCollectionKind",
            "_checkValueSize",
            "_MAX_COLLECTION_SIZE",
            "_MAX_INTEGER_BITS",
            "_checkIntegerBits",
            "_integerBitLength",
            "isConstructor",
            "Some",
            "None_",
            "Ok",
            "Err",
            "_valuesEqual",
            "_formatValue",
            "_formatFloat",
            "_roundNearest",
            "_reprString",
            "_stringifyValue",
            "_withGenoFormatter",
            "_GENO_FORMATTER",
            "_deepCopy",
            "get_field",
            "_divZero",
            "_safe_div",
            "_float_div",
            "_float_add",
            "_float_sub",
            "_float_mul",
            "_float_power",
            "_safe_add",
            "_safe_sub",
            "_safe_mul",
            "_safe_mod",
            "_safe_power",
            "_safe_lshift",
            "_safe_rshift",
            "_safe_bitor",
            "_safe_bitand",
            "_safe_bitxor",
            "_safe_neg",
            "_safe_bitnot",
            "_safe_index",
            "_PropagateReturn",
            "_propagate",
            "_genoPanic",
            "_genoPanicError",
            "_GenoContractViolation",
        }
    )
    | js_backend_builtin_helper_names()
)


def _browser_capability_bootstrap() -> str:
    """Return JS that grants capabilities declared by the browser target."""
    from .target_profile import TargetProfile

    caps = sorted(TargetProfile.load("browser").capabilities)
    return f"globalThis.__GENO_CAPS = {_json.dumps(caps)};\n"


def _browser_canvas_prologue() -> str:
    """Return the JS that binds the canvas before any Geno app code runs.

    The drawing and mouse builtins in the runtime prelude are guarded on
    ``_geno_canvas``/``_geno_ctx`` being defined, so a build that omits this
    prologue silently no-ops every draw call and never attaches the mouse
    listeners. Both the single-file and directory builds emit it.
    """
    return (
        "const _geno_canvas = document.getElementById('geno-canvas');\n"
        "const _geno_ctx = _geno_canvas.getContext('2d');\n"
        f"{_browser_capability_bootstrap()}"
    )


def _offset_source_map_lines(source_map_json: str, line_delta: int) -> str:
    """Offset generated source-map lines by prepending empty mapping lines."""
    if line_delta <= 0:
        return source_map_json

    source_map = _json.loads(source_map_json)
    mappings = source_map.get("mappings")
    if isinstance(mappings, str) and mappings:
        source_map["mappings"] = ";" * line_delta + mappings
    return _json.dumps(source_map)


def _coerce_canvas_dimension(value: object, name: str) -> int:
    """Coerce a canvas dimension before embedding it in HTML attributes."""
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        raise ValueError(f"{name} must be an integer canvas dimension")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer canvas dimension") from exc


def _init_prelude_sections() -> None:
    """Parse prelude into sections for tree-shaking."""
    global _PRELUDE_SECTIONS, _PRELUDE_ALL_NAMES, _PRELUDE_SECTION_DEPS
    global _PRELUDE_NAME_TO_SECTIONS, _PRELUDE_SECTION_CLOSURES

    # Split on "// ===" section headers
    sections: list[tuple[set, str]] = []
    all_names: set[str] = set()
    current_lines: list[str] = []
    current_names: set[str] = set()

    for line in JS_RUNTIME_PRELUDE.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("// ===") and current_lines:
            # Close previous section
            sections.append((current_names, "".join(current_lines)))
            all_names.update(current_names)
            current_lines = [line]
            current_names = set()
        else:
            current_lines.append(line)
            m = _PRELUDE_NAME_DEF_RE.match(stripped)
            if m:
                name = m.group(1) or m.group(2) or m.group(3)
                if name:
                    current_names.add(name)

    if current_lines:
        sections.append((current_names, "".join(current_lines)))
        all_names.update(current_names)

    # Build per-section dependency sets and section lookup tables.
    section_deps: list[set] = []
    name_to_sections: dict[str, list[int]] = {}
    for index, (names, _source) in enumerate(sections):
        for name in names:
            name_to_sections.setdefault(name, []).append(index)

    for _names, source in sections:
        deps = (set(_PRELUDE_IDENTIFIER_RE.findall(source)) & all_names) - _names
        section_deps.append(deps)

    section_closures: list[frozenset[int]] = []
    for index, deps in enumerate(section_deps):
        closure = {index}
        stack = [
            dep_index
            for dep_name in deps
            for dep_index in name_to_sections.get(dep_name, ())
        ]
        while stack:
            dep_index = stack.pop()
            if dep_index in closure:
                continue
            closure.add(dep_index)
            stack.extend(
                next_index
                for dep_name in section_deps[dep_index]
                for next_index in name_to_sections.get(dep_name, ())
            )
        section_closures.append(frozenset(closure))

    _PRELUDE_SECTIONS = sections
    _PRELUDE_ALL_NAMES = all_names
    _PRELUDE_SECTION_DEPS = section_deps
    _PRELUDE_NAME_TO_SECTIONS = {
        name: tuple(indices) for name, indices in name_to_sections.items()
    }
    _PRELUDE_SECTION_CLOSURES = section_closures


def _tree_shake_prelude(user_code: str) -> str:
    """Return only the prelude sections referenced by user_code."""
    if _PRELUDE_SECTIONS is None:
        _init_prelude_sections()

    assert _PRELUDE_SECTIONS is not None
    assert _PRELUDE_ALL_NAMES is not None
    assert _PRELUDE_NAME_TO_SECTIONS is not None
    assert _PRELUDE_SECTION_CLOSURES is not None

    referenced_names = set(_PRELUDE_IDENTIFIER_RE.findall(user_code))
    needed_sections: set[int] = set()
    for name in _CORE_NAMES | (referenced_names & _PRELUDE_ALL_NAMES):
        for section_index in _PRELUDE_NAME_TO_SECTIONS.get(name, ()):
            needed_sections.update(_PRELUDE_SECTION_CLOSURES[section_index])

    # Include sections that define any needed name (or define no names — preamble)
    parts: list[str] = []
    for index, (names, source) in enumerate(_PRELUDE_SECTIONS):
        if not names or index in needed_sections:
            parts.append(source)
    return "".join(parts)


_JS_RESERVED = frozenset(
    {
        "break",
        "case",
        "catch",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "finally",
        "for",
        "function",
        "if",
        "in",
        "instanceof",
        "new",
        "return",
        "switch",
        "this",
        "throw",
        "try",
        "typeof",
        "null",
        "var",
        "void",
        "while",
        "with",
        "class",
        "const",
        "enum",
        "export",
        "extends",
        "import",
        "super",
        "implements",
        "interface",
        "let",
        "package",
        "private",
        "protected",
        "public",
        "static",
        "yield",
        "await",
        "async",
        # Not keywords, but strict-mode code cannot bind them.
        "eval",
        "arguments",
    }
)

_JS_RECORD_FORBIDDEN_FIELD_NAMES = frozenset(
    {
        "_tag",
        "__proto__",
        "constructor",
        "prototype",
    }
)

# Each arithmetic builtin's Int and Float runtime function.
_ARITHMETIC_FUNCTIONS = {
    "add": ("_safe_add", "_float_add"),
    "subtract": ("_safe_sub", "_float_sub"),
    "multiply": ("_safe_mul", "_float_mul"),
    "divide": ("_safe_div", "_float_div"),
}

_JS_EMITTED_LOCAL_HELPER_NAMES = frozenset(
    {
        "_GENO_MAP",
        "_GENO_STRING",
        "_GenoContractViolation",
        "_genoContractViolation",
        "_compareGenoValues",
        "_compareOrderedValues",
        "_mapSet",
        "_safe_bitnot",
        "_safe_neg",
        "_safe_sub",
        "_stringCharAt",
        "_stringLength",
        "_stringSubstring",
    }
)
# CommonJS module scope. Node loads a file that declares one of these at its
# top level as an ES module instead, where `require` does not exist.
_JS_COMMONJS_NAMES = frozenset(
    {"__dirname", "__filename", "exports", "module", "require"}
)
_JS_HOST_INTRINSIC_NAMES = _JS_COMMONJS_NAMES | frozenset(
    {
        "Array",
        "BigInt",
        "Date",
        "Error",
        "fetch",
        "document",
        "Infinity",
        "JSON",
        "Map",
        "Math",
        "Number",
        "Object",
        "Promise",
        "parseFloat",
        "parseInt",
        "RegExp",
        "Set",
        "String",
        "Symbol",
        "XMLHttpRequest",
        "console",
        "globalThis",
        "process",
        "undefined",
        "requestAnimationFrame",
        "window",
    }
)
_JS_FIXED_GLOBAL_NAMES = frozenset(
    {
        "_geno_canvas",
        "_geno_ctx",
        "_geno_entry_main",
        "_geno_frame",
        "_geno_last_ts",
        "_geno_state",
        "_GENO_CREATE_REQUIRE",
        "_GENO_TRACE",
        "_genoTraceAnchor",
        "_main_result",
    }
)


_JS_LOCAL_RESERVED_NAMES = (
    frozenset(
        {
            "isConstructor",
            "Some",
            "None_",
            "Ok",
            "Err",
            "get_field",
            "_genoOwnField",
            "_genoOwnIndex",
            "_genoUnsharedPart",
            "_genoSlice",
            "_genoFormatSpec",
            "_GenoTailCall",
            "_divZero",
            "_safe_index",
            "_safe_index_set",
            "_safe_div",
            "_float_div",
            "_float_add",
            "_float_sub",
            "_float_mul",
            "_float_power",
            "_safe_add",
            "_safe_mul",
            "_safe_mod",
            "_safe_power",
            "_safe_lshift",
            "_safe_rshift",
            "_safe_bitor",
            "_safe_bitand",
            "_safe_bitxor",
            "_GenoFString",
            "_checkCollectionSize",
            "_checkCollectionKind",
            "_checkValueSize",
            "_MAX_COLLECTION_SIZE",
            "_MAX_INTEGER_BITS",
            "_checkIntegerBits",
            "_integerBitLength",
            "_deepCopy",
            "_valuesEqual",
            "_formatValue",
            "_formatFloat",
            "_roundNearest",
            "_reprString",
            "_stringifyValue",
            "_withGenoFormatter",
            "_GENO_FORMATTER",
            "GenoArray",
            "array_new",
            "array_from_list",
            "array_get",
            "array_set",
            "array_length",
            "array_to_list",
            "floor_",
            "ceil_",
            "format_",
            "GenoSet",
            "set_new",
            "set_from_list",
            "set_add",
            "set_remove",
            "set_contains",
            "set_size",
            "set_to_list",
            "set_union",
            "set_intersection",
            "_propagate",
            "_PropagateReturn",
            "_genoPanic",
        }
    )
    | _JS_EMITTED_LOCAL_HELPER_NAMES
    | _JS_HOST_INTRINSIC_NAMES
    | js_backend_builtin_helper_names()
    # The isolated `geno run` worker's private host channel (proposal 0013).
    # The JS prelude has no such names, but reserving them here too (for
    # locals as well as top-level definitions and references) means
    # `geno check --target js` never accepts a program `geno run` rejects.
    | ISOLATED_HOST_PRIVATE_NAMES
)

_JS_PRELUDE_BINDING_RE = _re.compile(
    r"^(?:(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)"
    r"|class\s+([A-Za-z_$][A-Za-z0-9_$]*)"
    r"|(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*))\b",
    _re.MULTILINE,
)
JS_RESERVED_PRELUDE_NAMES = (
    (
        frozenset(
            next(name for name in match.groups() if name is not None)
            for match in _JS_PRELUDE_BINDING_RE.finditer(JS_RUNTIME_PRELUDE)
        )
        - frozenset(all_builtin_names())
    )
    | _JS_LOCAL_RESERVED_NAMES
    | _JS_FIXED_GLOBAL_NAMES
)
JS_DIRECT_REFERENCE_RESERVED_NAMES = (
    JS_RESERVED_PRELUDE_NAMES - _JS_HOST_INTRINSIC_NAMES
)


@lru_cache(maxsize=1)
def _js_host_names() -> frozenset[str]:
    """Runtime names a Geno identifier is renamed away from (0011).

    Underscored runtime internals such as ``_GENO_CAPS`` stay rejected instead.
    """
    names = (JS_RESERVED_PRELUDE_NAMES | _JS_LOCAL_RESERVED_NAMES) - (
        geno_runtime_names() | _JS_RESERVED
    )
    return frozenset(
        name for name in names if not name.startswith("_") or name in _JS_COMMONJS_NAMES
    )


@lru_cache(maxsize=1)
def _js_renamed_names() -> frozenset[str]:
    """Every name `_mangle_name` renames: keywords get `_kw`, the rest `_g`."""
    renamed = _JS_RESERVED - geno_runtime_names()
    return _js_host_names() | {name for name in renamed if not name.startswith("_")}


class JSCompileError(BackendCompileError):
    """Raised when JS compilation detects an unsafe or invalid program."""


def _js_record_field_problem(field_name: str) -> str | None:
    """Why *field_name* is not an inert JS data property, if it is not."""
    if field_name not in _JS_RECORD_FORBIDDEN_FIELD_NAMES:
        return None
    if field_name == "_tag":
        return "conflicts with the JS runtime discriminator"
    return "is prototype-sensitive in JavaScript record output"


def _validate_js_record_field_name(field_name: str, *, context: str) -> None:
    """Reject field names that are not inert JS data properties."""
    problem = _js_record_field_problem(field_name)
    if problem is not None:
        raise JSCompileError(f"Field name '{field_name}' {context} {problem}")


# =========================================================================
# Source Map V3 helpers
# =========================================================================

_VLQ_BASE64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _vlq_encode(value: int) -> str:
    """Encode a single integer as a VLQ base64 string."""
    vlq = (-value << 1) + 1 if value < 0 else value << 1
    encoded = ""
    while True:
        digit = vlq & 0x1F
        vlq >>= 5
        if vlq > 0:
            digit |= 0x20
        encoded += _VLQ_BASE64[digit]
        if vlq == 0:
            break
    return encoded


@dataclass
class _JSBlockScope:
    """One JavaScript block while compiling a function body.

    ``declared`` are the names this block has already declared; ``rebound``
    are the names it declares more than once, which must be introduced with
    ``let`` so the later occurrences can be plain assignments. ``overrides``
    keeps nested shadows distinct during initializer evaluation.
    """

    declared: set[str] = field(default_factory=set)
    rebound: set[str] = field(default_factory=set)
    overrides: dict[str, str] = field(default_factory=dict)


def _type_defs_by_scope(programs: Iterable[Program]) -> dict[str, TypeDef]:
    return {
        defn._json_constructor_scope: defn
        for program in programs
        for defn in program.definitions
        if isinstance(defn, TypeDef) and defn._json_constructor_scope
    }


def _bind_type_params(type_: Type, bindings: Mapping[str, Type]) -> Type:
    """Replace a definition's own type parameters, rigid or not, in *type_*."""
    if not bindings:
        return type_
    if isinstance(type_, (TypeVar, TypeParam)):
        return bindings.get(type_.name, type_)
    return map_type(type_, lambda child: _bind_type_params(child, bindings))


class JSCompiler(BaseCompiler):
    """Compiles Geno AST to JavaScript source code."""

    def __init__(self, track_source_map: bool = True):
        super().__init__()
        self._track_source_map = track_source_map

        # Source map tracking
        self._out_line = 0  # current output line (0-based)
        self._source_files: list[str] = []  # ordered source filenames
        self._source_index: dict[str, int] = {}  # filename -> index
        # mappings: list of (out_line, out_col, src_idx, src_line, src_col)
        self._mappings: list[tuple[int, int, int, int, int]] = []
        self._mapping_buffer_depth = 0
        self._deferred_mappings: list[tuple[int, int, int]] = []
        self._emit_function_assignments = False
        # Stack of JavaScript block scopes.  JS is block scoped, so nesting
        # needs no help, but it rejects two `const` declarations of one name
        # in a single block -- which is what a same-scope Geno rebind
        # (`let x = 1` then `let x = 2`) used to emit, making the program a
        # SyntaxError that would not run at all.
        self._js_block_scopes: list[_JSBlockScope] = []
        # Copies of generic functions (see _js_generics), the module
        # being compiled, and while compiling a copy, the types that
        # replace its type parameters and the name it is emitted under.
        self._spec_plan = SpecializationPlan()
        self._current_module: str | None = None
        # Every type definition of the program or project, by its scope
        # (``UserType.definition_scope``): two modules can share a type name.
        self._scoped_type_defs: dict[str, TypeDef] = {}
        # After ``compile_project``: the entry module's object and the names
        # it holds, for the ES module exports.
        self.entry_module: tuple[str, tuple[str, ...]] | None = None
        self._type_subst: dict[str, Type] = {}
        self._function_name_override: str | None = None
        # Proposal 0022: the self tail calls of the function being compiled,
        # by node identity, and that function's parameters. A call in the
        # first set assigns the parameters and continues the labelled body
        # loop; one in the second returns a `_GenoTailCall` to the trampoline.
        self._tail_loop_calls: dict[int, FunctionCall] = {}
        self._tail_trampoline_calls: set[int] = set()
        self._tail_params: list[Parameter] = []
        self._tail_label = ""
        self._tail_carriers: list[str] = []
        # Proposal 0018: the runtime trace table of a Node entry or test build.
        self._trace: TraceRecorder | None = None
        self.trace_absolute_paths: bool = False
        # Hoisted UserType display shapes emitted once per compiled unit so
        # recursive or diamond ADTs do not expand exponentially inline.
        self._shared_fstring_shapes: (
            dict[tuple[str | None, UserType], tuple[str, str]] | None
        ) = None
        # Hoisted UserType stringify functions emitted once per compiled unit
        # so nested/mutually recursive ADTs do not inline exponentially.
        self._shared_formatters: (
            dict[tuple[str | None, UserType], tuple[str, str]] | None
        ) = None

    _BUILTIN_NAME_MAP: dict[str, str] = js_backend_builtin_name_map()

    def _mangle_name(self, name: str) -> str:
        if "$" in name:
            base, _, suffix = name.partition("$")
            return f"{self._mangle_name(base)}${suffix}"
        return super()._mangle_name(name)

    @staticmethod
    def _target_name(name: str) -> str:
        if "$" in name:
            # A generic function's specialized copy: `show$g1`. Geno names
            # never contain `$`, so only the base part needs mangling.
            base, _, suffix = name.partition("$")
            return f"{JSCompiler._target_name(base)}${suffix}"
        mapped = JSCompiler._BUILTIN_NAME_MAP.get(name)
        if mapped is not None:
            return mapped
        if name in _JS_RESERVED:
            return f"{name}_kw"
        if name in _js_host_names():
            # `fetch`, `Error`, `get_field`: a host or runtime name (see
            # host_names.py).
            return f"{name}{HOST_NAME_SUFFIX}"
        return name

    @contextmanager
    def _function_scope(
        self,
        bound_names: Iterable[str] = (),
        statements: Sequence[Statement] = (),
    ) -> Iterator[None]:
        """Open the outermost block of a function or block-lambda body."""
        with self._block_scope(bound_names, statements):
            yield

    @contextmanager
    def _block_scope(
        self,
        bound_names: Iterable[str] = (),
        statements: Sequence[Statement] = (),
        *,
        initialize_module_shadows: bool = True,
    ) -> Iterator[None]:
        """Track the names declared directly in one JavaScript block."""
        names = set(bound_names)
        self._js_block_scopes.append(
            _JSBlockScope(
                declared=names,
                rebound=self._rebound_names(statements),
                overrides={name: self._mangle_name(name) for name in names},
            )
        )
        try:
            if initialize_module_shadows:
                self._initialize_module_constant_shadows(statements)
            yield
        finally:
            self._js_block_scopes.pop()

    def _initialize_module_constant_shadows(
        self, statements: Sequence[Statement]
    ) -> None:
        for name in sorted(self._direct_binding_names(statements)):
            outer = self._active_module_bindings.get(name)
            if (
                name in self._module_constant_names
                and self._compiled_identifier_name(name) == outer
            ):
                # Preserve a live local cell for closures made before the
                # eventual declaration, without a temporal dead zone.
                keyword = self._binding_keyword(name, "let")
                target = self._compiled_identifier_name(name)
                self._writeln(f"{keyword}{target} = {outer};")

    @staticmethod
    def _rebound_names(statements: Sequence[Statement]) -> set[str]:
        """Names bound more than once directly in *statements*.

        Only the block's own statements count -- a binding inside a nested
        `if` lives in its own JavaScript block and never collides.
        """
        seen: set[str] = set()
        rebound: set[str] = set()
        for stmt in statements:
            if isinstance(stmt, (LetStatement, VarStatement)):
                names = [stmt.name]
            elif isinstance(stmt, TupleDestructureStatement):
                names = stmt.names
            elif isinstance(stmt, PatternDestructureStatement):
                names = sorted(pattern_bound_names(stmt.pattern))
            else:
                continue
            for name in names:
                if name in seen:
                    rebound.add(name)
                seen.add(name)
        return rebound

    def _binding_keyword(self, name: str, keyword: str) -> str:
        """Return the declaration keyword (with trailing space) for *name*.

        A name this block has already declared is re-bound with a plain
        assignment: Geno treats a same-scope `let x` twice as a rebind, so a
        closure made in between must observe the new value -- which rules out
        introducing a second, separate binding.  A name the block re-binds
        later must therefore be introduced with `let` rather than `const`.
        """
        if not self._js_block_scopes:
            return f"{keyword} "
        scope = self._js_block_scopes[-1]
        if name in scope.declared:
            return ""
        scope.declared.add(name)
        # Geno resolves an initializer before introducing its binding. Rename
        # shadows so JavaScript's temporal dead zone cannot capture earlier
        # references, including the initializer itself.
        if any(name in outer.declared for outer in self._js_block_scopes[:-1]):
            scope.overrides[name] = self._fresh_temp()
        else:
            scope.overrides[name] = self._mangle_name(name)
        return "let " if name in scope.rebound else f"{keyword} "

    def _compiled_identifier_name(self, name: str) -> str:
        for scope in reversed(self._js_block_scopes):
            if name in scope.overrides:
                return scope.overrides[name]
        return self._global_reference(name)

    def _emit_global_alias(self, alias: str, target: str) -> None:
        self._writeln(f"const {alias} = {target};")

    def _compile_for_statement(self, stmt: ForStatement) -> None:
        iterable = self._compile_expr(stmt.iterable)
        with self._block_scope(statements=stmt.body, initialize_module_shadows=False):
            self._binding_keyword(stmt.variable, "let")
            variable = self._compiled_identifier_name(stmt.variable)
            self._writeln(self._for_open(variable, iterable))
            self._indent()
            self._initialize_module_constant_shadows(stmt.body)
            for statement in stmt.body:
                self._compile_statement(statement)
            self._dedent()
            self._emit_block_close()

    def _compile_assign_statement(self, stmt: AssignStatement) -> None:
        if self._compile_growth(stmt):
            return
        value = self._compile_expr(stmt.value)
        value = self._bound_value(
            value, stmt.value, owns=stmt._owns_value, mutable=True
        )
        self._writeln(f"{self._compiled_identifier_name(stmt.target)} = {value};")

    def _compile_sequence_literal(
        self, expr: ListLiteral | TupleExpr, kind: str
    ) -> str:
        """Check the size of the literal only: its parts are checked as they
        are made, so walking them again would cost what they hold."""
        elements = ", ".join(self._compile_expr(e) for e in expr.elements)
        size = len(expr.elements)
        if size == 0:
            return "[]"
        return (
            f"({size} <= _MAX_COLLECTION_SIZE ? [{elements}]"
            f' : _checkCollectionKind("{kind}", {size}))'
        )

    @staticmethod
    def _list_growth_guard(name: str) -> str:
        return (
            f"if ({name}.length + 1 > _MAX_COLLECTION_SIZE) {{ "
            f'throw new Error("List size exceeds limit (" + '
            f"({name}.length + 1) + "
            f'" > " + _MAX_COLLECTION_SIZE + ")"); }}'
        )

    def _emit_main_result(
        self,
        main_def: FunctionDef | None,
        *,
        type_aliases: dict[str, TypeAlias] | None = None,
        kind: EntrypointResultKind = EntrypointResultKind.OTHER,
        node_host: bool = True,
    ) -> None:
        """Emit host-boundary handling for a completed main call.

        ``node_host`` says whether this artifact runs somewhere with a process
        exit status. It comes from the compile target's profile, never from
        inspecting a ``process`` global at runtime: a browser bundle carrying a
        ``process`` polyfill would pass that check and silently stop displaying
        its result, which is the behaviour a browser artifact is supposed to
        keep (docs/spec/v0.5.md 4.1.1).
        """
        resolved_return_type = (
            main_def.__dict__.get("_resolved_return_type")
            if main_def is not None
            else None
        )
        main_result_type = (
            resolved_return_type
            if isinstance(resolved_return_type, Type)
            else self._annotation_to_type(
                main_def.return_type, type_aliases=type_aliases
            )
            if main_def is not None
            else None
        )
        if not kind.is_result:
            self._emit_main_value(
                "_main_result", main_result_type, kind=kind, node_host=node_host
            )
            return
        # Proposal 0009: an `Err` is reported on the error stream with status 1,
        # and an `Ok` is then handled as a `main` returning its value would be.
        ok_type: Type | None = None
        err_type: Type | None = None
        if isinstance(main_result_type, ResultType):
            ok_type, err_type = main_result_type.ok_type, main_result_type.err_type
        self._writeln('if (_main_result._tag === "Err") {')
        self._indent()
        self._writeln("const _main_error = _main_result.error;")
        rendered_error = self._compile_formatted_value(
            "_main_error", err_type, mode="display", top_level=True
        )
        self._writeln(f'console.error("Error: " + {rendered_error});')
        if node_host:
            self._writeln("process.exitCode = 1;")
        self._dedent()
        self._writeln("} else {")
        self._indent()
        self._writeln("const _main_ok = _main_result.value;")
        self._emit_main_value(
            "_main_ok", ok_type, kind=kind.ok_kind, node_host=node_host
        )
        self._dedent()
        self._writeln("}")

    def _emit_main_value(
        self,
        name: str,
        value_type: Type | None,
        *,
        kind: EntrypointResultKind,
        node_host: bool,
    ) -> None:
        """Emit the status or display line for a completed main's value."""
        if kind is EntrypointResultKind.INT and node_host:
            # The result is the status, so it is never displayed.
            # `process.exitCode` rather than `process.exit` so stdout still
            # flushes. JavaScript's `%` truncates toward zero where Python's
            # floors, so a bare `% 256` would leave -1 as -1; the doubled form
            # matches `geno/exit_status.py`, which is the one definition of this
            # normalization. A standalone artifact cannot import geno, so the
            # expression is inlined here as it is in the Python backend.
            self._writeln(f"process.exitCode = (({name} % 256) + 256) % 256;")
            return
        rendered_main = self._compile_formatted_value(
            name,
            value_type,
            mode="display",
            top_level=True,
        )
        self._writeln(f"if ({name} !== null && {name} !== undefined) {{")
        self._indent()
        self._writeln(f"_genoWriteOutput({rendered_main});")
        self._dedent()
        self._writeln("}")

    def _emit_entry_main_call(
        self,
        call: str,
        main_def: FunctionDef | None,
        *,
        kind: EntrypointResultKind,
        esm: bool,
        node_host: bool,
        type_aliases: dict[str, TypeAlias] | None = None,
    ) -> None:
        """Emit the call of ``main`` and the handling of its result.

        A Node entry build (one with a trace table) reports an uncaught
        failure as a Geno report and ends the process at once (proposal
        0018, section 9). Its process-wide settings (the unlimited stack
        trace limit, blocking stdout and stderr, and the
        ``unhandledRejection`` reporter) are made here on the entry path
        only: inside the ESM entry guard, so importing an
        ES module build changes nothing, and just before the call in
        CommonJS. A browser build keeps native errors, as in 0.6.
        """
        is_async = main_def is not None and is_async_execution_form(main_def)
        traced = self._trace is not None
        self._writeln()
        if esm:
            self._open_esm_entrypoint_guard()
        report_args = "_GENO_TRACE, _genoTraceAnchor"
        # A CommonJS build owns the process only when Node runs it as the
        # entry module; a host that require()s it keeps 0.6's behaviour (a
        # synchronous failure propagates to the requirer) and none of its
        # process-wide settings change. The ESM guard already decided.
        owner: str | None = None
        if traced and not esm:
            owner = self._fresh_temp()
            self._writeln(
                f'const {owner} = typeof require !== "undefined" && '
                'typeof module !== "undefined" && require.main === module;'
            )
            self._writeln(f"if ({owner}) _genoInstallReporter({report_args});")
        elif traced:
            self._writeln(f"_genoInstallReporter({report_args});")
        if is_async:
            self._writeln("(async () => {")
            self._indent()
            if traced:
                self._writeln("_genoMainRunning = true;")
            self._writeln(f"const _main_result = await {call};")
            if traced:
                self._writeln("_genoMainRunning = false;")
        elif traced:
            self._writeln("try {")
            self._indent()
            self._writeln(f"const _main_result = {call};")
        else:
            self._writeln(f"const _main_result = {call};")
        self._emit_main_result(
            main_def,
            type_aliases=type_aliases,
            kind=kind,
            node_host=node_host,
        )
        if is_async:
            self._dedent()
            if traced and owner is not None:
                failure = self._fresh_temp()
                self._writeln(f"}})().catch({failure} => {{")
                self._indent()
                self._writeln(
                    f"if ({owner}) _genoReportUncaught({failure}, {report_args});"
                )
                self._writeln(
                    f"else {{ console.error({failure}); process.exitCode = 1; }}"
                )
                self._dedent()
                self._writeln("});")
            elif traced:
                failure = self._fresh_temp()
                self._writeln(
                    f"}})().catch({failure} => "
                    f"_genoReportUncaught({failure}, {report_args}));"
                )
            else:
                self._writeln(
                    "})().catch(e => { console.error(e); process.exitCode = 1; });"
                )
        elif traced:
            failure = self._fresh_temp()
            self._dedent()
            self._writeln(f"}} catch ({failure}) {{")
            self._indent()
            if owner is not None:
                self._writeln(f"if (!{owner}) throw {failure};")
            self._writeln(f"_genoReportUncaught({failure}, {report_args});")
            self._dedent()
            self._writeln("}")
        if esm:
            self._dedent()
            self._writeln("}")

    def _open_esm_entrypoint_guard(self) -> None:
        """Guard ESM main execution so importing the module is side-effect safe."""
        file_url_to_path = self._fresh_temp()
        create_require = self._fresh_temp()
        realpath_sync = self._fresh_temp()
        entry_require = self._fresh_temp()
        is_eval = self._fresh_temp()
        fallback_main = self._fresh_temp()
        self._writeln(
            f'import {{ fileURLToPath as {file_url_to_path} }} from "node:url";'
        )
        self._writeln(
            f'import {{ createRequire as {create_require} }} from "node:module";'
        )
        self._writeln(f'import {{ realpathSync as {realpath_sync} }} from "node:fs";')
        self._writeln(f"const {entry_require} = {create_require}(import.meta.url);")
        self._writeln(
            f"const {is_eval} = process.execArgv.some(arg => "
            "arg === '--eval' || arg.startsWith('--eval=') || "
            "(arg.startsWith('-e') && !arg.startsWith('--')) || "
            "arg === '--print' || arg.startsWith('--print=') || "
            "(arg.startsWith('-p') && !arg.startsWith('--')));"
        )
        self._writeln(f"let {fallback_main} = false;")
        self._writeln(f"if (!{is_eval} && process.argv[1]) {{")
        self._indent()
        self._writeln("try {")
        self._indent()
        self._writeln(
            f"{fallback_main} = "
            f"{realpath_sync}({file_url_to_path}(import.meta.url)) === "
            f"{realpath_sync}({entry_require}.resolve(process.argv[1]));"
        )
        self._dedent()
        self._writeln("} catch {")
        self._indent()
        self._writeln(f"{fallback_main} = false;")
        self._dedent()
        self._writeln("}")
        self._dedent()
        self._writeln("}")
        self._writeln(
            "if (typeof process === 'object' && process !== null && "
            "(import.meta.main === true || "
            "(typeof import.meta.main !== 'boolean' && "
            f"{fallback_main}))) {{"
        )
        self._indent()

    # =========================================================================
    # Core compilation
    # =========================================================================

    def compile(
        self,
        program: Program,
        tree_shake: bool = True,
        *,
        esm: bool = False,
        node_host: bool = True,
    ) -> str:
        # Compile user code into a separate buffer first
        self.output = StringIO()
        self.indent_level = 0
        self._reset_definition_state()
        self._shared_fstring_shapes = {}
        self._shared_formatters = {}
        self._shadow_runtime_names(program)
        self._active_module_bindings = {}
        self._reserve_user_temp_names(program)
        self._out_line = 0
        self._source_files = []
        self._source_index = {}
        self._mappings = []
        self._deferred_mappings = []
        self._emit_function_assignments = False

        # First pass: collect type, function, trait, and impl definitions
        collect_definitions(program, into=self._definition_index)
        self._scoped_type_defs = _type_defs_by_scope([program])
        self._spec_plan = plan_specializations(
            [(None, program)], examples=self.test_cases is not None
        )
        self._current_module = None

        # Validate no user names shadow prelude names
        self._validate_runtime_name_collisions(
            program,
            JS_RESERVED_PRELUDE_NAMES - _js_renamed_names(),
            _JS_LOCAL_RESERVED_NAMES - _js_renamed_names(),
            JSCompileError,
            direct_reference_reserved_names=(
                JS_DIRECT_REFERENCE_RESERVED_NAMES - _js_renamed_names()
            ),
        )
        self._validate_renamed_identifiers(program, JSCompileError)

        # Detect app mode (init/update/render lifecycle functions) and main.
        func_names = {d.name for d in program.definitions if isinstance(d, FunctionDef)}
        is_app_mode = {"init", "update", "render"}.issubset(
            func_names
        ) and "main" not in func_names
        main_def = next(
            (
                d
                for d in program.definitions
                if isinstance(d, FunctionDef) and d.name == "main"
            ),
            None,
        )
        # A Node entry or test-harness build starts with the trace table's
        # anchor (proposal 0018); browser builds and libraries carry no table.
        testing = self.test_cases is not None
        self._registers_json_constructors = self._uses_typed_json([program])
        self._copy_elision_plan = CopyElisionPlan.analyze([program])
        anchor_at = (
            self._begin_trace(self._entry_trace_filename(program, main_def))
            if node_host and (testing or (main_def is not None and not is_app_mode))
            else -1
        )
        self._test_module = None
        if testing:
            self._writeln(f"const {TEST_REGISTRY_NAME} = [];")

        self._compile_module_constants(program)

        # Compile all definitions
        for defn in program.definitions:
            if isinstance(defn, TypeDef):
                self._compile_type_def(defn)
            elif isinstance(defn, FunctionDef):
                self._compile_function_def(defn)
                self._compile_specializations(defn)
            elif isinstance(defn, ImplDef):
                self._compile_impl_def(defn)
            elif isinstance(defn, ImportStatement):
                # Aliased imports (import Foo as F) emit a const binding.
                # Non-aliased imports are resolved by the project compile path
                # which concatenates modules in dependency order, so no codegen
                # is needed here for the single-program path.
                if defn.alias:
                    alias = self._mangle_name(defn.alias)
                    self._write(f"const {alias} = {defn.module_name};\n")
            # A TestBlock is compiled only in a test-harness build, below.

        self._register_test_blocks(program)
        self._emit_trait_dispatchers()
        self._emit_global_aliases()

        if testing:
            # A test-harness build calls neither `main` nor the app loop.
            self._trace_end_of_body()
        elif is_app_mode:
            # App mode: emit requestAnimationFrame loop
            self._writeln()
            self._writeln("// App mode: game loop")
            self._writeln("let _geno_state = init();")
            self._writeln("let _geno_last_ts = 0;")
            self._writeln("function _geno_frame(ts) {")
            self._indent()
            self._writeln(
                "const dt = _geno_last_ts === 0 ? 0.016 : (ts - _geno_last_ts) / 1000;"
            )
            self._writeln("_geno_last_ts = ts;")
            self._writeln("_geno_state = update(_geno_state, dt);")
            self._writeln("render(_geno_state);")
            self._writeln("_geno_clear_pressed_keys();")
            self._writeln("_geno_clear_mouse_clicked();")
            self._writeln("requestAnimationFrame(_geno_frame);")
            self._dedent()
            self._writeln("}")
            self._writeln("requestAnimationFrame(_geno_frame);")
        elif main_def is not None:
            # Standard mode: call main
            self._trace_end_of_body()
            self._emit_entry_main_call(
                "main()",
                main_def,
                kind=classify_entrypoint_result(program),
                esm=esm,
                node_host=node_host,
            )

        marked_code = str(self.output.getvalue())
        user_code = self._finish_trace(marked_code, anchor_at)

        shared_formatters = self._render_shared_formatters()
        # Prepend the prelude (tree-shaken or full). The shaker reads the
        # code without the trace table, whose text names host functions.
        if tree_shake:
            shake_input = TRACE_ANY_MARKER.sub("", marked_code)
            if shared_formatters:
                shake_input = shake_input + "\n" + shared_formatters
            prelude = _tree_shake_prelude(shake_input)
        else:
            prelude = JS_RUNTIME_PRELUDE

        # Re-build output with prelude + user code, updating line tracking
        self.output = StringIO()
        self._out_line = 0
        self._write(prelude)
        self._write("\n")
        shared_shapes = self._render_shared_fstring_shapes()
        if shared_shapes:
            self._write(shared_shapes)
        if shared_formatters:
            self._write(shared_formatters)
        self._write(_JS_GENERATED_CODE_MARKER)

        # Offset all recorded source mappings by the prelude line count
        if self._track_source_map:
            prelude_lines = self._out_line
            self._mappings = [
                (out_line + prelude_lines, out_col, src_idx, src_line, src_col)
                for out_line, out_col, src_idx, src_line, src_col in self._mappings
            ]

        self._write(user_code)
        return str(self.output.getvalue())

    def compile_project(
        self,
        dep_graph,
        tree_shake: bool = True,
        *,
        esm: bool = False,
        node_host: bool = True,
    ) -> str:
        """Compile all modules in a DependencyGraph to a single JS file.

        Modules are emitted in topological order (dependencies first).
        The runtime prelude is written once at the top.
        """
        self.output = StringIO()
        self.indent_level = 0
        self._reset_definition_state()
        self._shared_fstring_shapes = {}
        self._shared_formatters = {}
        self._active_module_bindings = {}
        for program in dep_graph.parsed.values():
            self._shadow_runtime_names(program)
            self._reserve_user_temp_names(program)
            self._validate_runtime_name_collisions(
                program,
                JS_RESERVED_PRELUDE_NAMES - _js_renamed_names(),
                _JS_LOCAL_RESERVED_NAMES - _js_renamed_names(),
                JSCompileError,
                top_level_dispatchers_share_scope=False,
                direct_reference_reserved_names=(
                    JS_DIRECT_REFERENCE_RESERVED_NAMES - _js_renamed_names()
                ),
            )
        for mod_name in dep_graph.sorted_modules:
            try:
                validate_module_name(mod_name)
            except ValueError as exc:
                raise JSCompileError(str(exc)) from exc
            if mod_name in _JS_RESERVED:
                raise JSCompileError(
                    f"Invalid JavaScript module name '{mod_name}': reserved keyword"
                )
            if (
                mod_name in JS_RESERVED_PRELUDE_NAMES
                and mod_name not in _JS_HOST_INTRINSIC_NAMES
            ):
                raise JSCompileError(f"'{mod_name}' is a reserved runtime module name")
        module_bindings = {
            mod_name: self._fresh_temp() for mod_name in dep_graph.sorted_modules
        }
        self._out_line = 0
        self._source_files = []
        self._source_index = {}
        self._mappings = []
        self._deferred_mappings = []

        entrypoint = dep_graph.start_module
        ep_program = dep_graph.parsed.get(entrypoint)
        func_names: set[str] = set()
        main_def: FunctionDef | None = None
        if ep_program:
            func_names = {
                d.name for d in ep_program.definitions if isinstance(d, FunctionDef)
            }
            main_def = next(
                (
                    d
                    for d in ep_program.definitions
                    if isinstance(d, FunctionDef) and d.name == "main"
                ),
                None,
            )
        is_app_mode = {"init", "update", "render"}.issubset(
            func_names
        ) and "main" not in func_names
        # A Node entry or test-harness build starts with the trace table's
        # anchor (proposal 0018); browser builds and libraries carry no table.
        anchor_at = (
            self._begin_trace(self._entry_trace_filename(ep_program, main_def))
            if node_host
            and (
                self.test_cases is not None
                or (main_def is not None and not is_app_mode)
            )
            else -1
        )
        if self.test_cases is not None:
            self._writeln(f"const {TEST_REGISTRY_NAME} = [];")
        self._registers_json_constructors = self._uses_typed_json(
            dep_graph.parsed.values()
        )
        self._copy_elision_plan = CopyElisionPlan.analyze(dep_graph.parsed.values())
        self._emit_function_assignments = False
        self._spec_plan = plan_specializations(
            (
                (mod_name, dep_graph.parsed[mod_name])
                for mod_name in dep_graph.sorted_modules
            ),
            examples=self.test_cases is not None,
        )
        if self._needs_impl_table(dep_graph.parsed.values()):
            self._shared_impl_table = self._fresh_temp()
            self._writeln(f"const {self._shared_impl_table} = new Map();")
        self._scoped_type_defs = _type_defs_by_scope(dep_graph.parsed.values())
        self._module_names = resolve_module_names(
            (mod_name, dep_graph.parsed[mod_name])
            for mod_name in dep_graph.sorted_modules
        )

        # Compile each module in topological order
        for mod_name in dep_graph.sorted_modules:
            program = dep_graph.parsed[mod_name]
            names = self._module_names[mod_name]
            imported_members = self._open_module_scope(
                program, names, module_bindings, JSCompileError
            )

            self._write(f"\n\n// === Module: {module_display_name(mod_name)} ===\n")
            self._writeln(f"const {module_bindings[mod_name]} = (() => {{")
            self._indent()

            for local_name, (imported_module, name) in sorted(imported_members.items()):
                member = self._module_member(module_bindings[imported_module], name)
                self._writeln(f"const {self._mangle_name(local_name)} = {member};")

            self._current_module = mod_name
            self._test_module = mod_name
            self._display_module = None if mod_name == entrypoint else mod_name
            self._compile_module_constants(program)

            # Compile definitions
            for defn in program.definitions:
                if isinstance(defn, TypeDef):
                    self._compile_type_def(defn)
                elif isinstance(defn, FunctionDef):
                    self._compile_function_def(defn)
                    self._compile_specializations(defn)
                elif isinstance(defn, ImplDef):
                    self._compile_impl_def(defn)
                # A TestBlock is compiled only in a test-harness build.
            self._register_test_blocks(program)
            self._emit_trait_dispatchers()
            self._emit_global_aliases()
            self._current_module = None
            self._display_module = None

            members = self._module_members(
                mod_name, module_bindings, is_entry=mod_name == entrypoint
            )
            if mod_name == entrypoint:
                exported = tuple(key for key in members if "$" not in key)
                self.entry_module = (module_bindings[mod_name], exported)
            attrs = ", ".join(f"{key}: {value}" for key, value in members.items())
            self._writeln(f"return {{{attrs}}};" if attrs else "return {};")
            self._dedent()
            self._writeln("})();")
            self._active_module_bindings = {}
            self._imported_func_param_names = {}

        # Add main call from entrypoint module
        entry_binding = module_bindings[entrypoint]
        entrypoint_type_aliases: dict[str, TypeAlias] = {}
        if ep_program:
            entrypoint_type_aliases = visible_type_aliases(ep_program, dep_graph.parsed)

        if self.test_cases is not None:
            # A test-harness build calls neither `main` nor the app loop.
            self._trace_end_of_body()
        elif is_app_mode:
            # App mode: emit requestAnimationFrame loop
            self._writeln()
            self._writeln("// App mode: game loop")
            self._writeln(f"let _geno_state = {entry_binding}['init']();")
            self._writeln("let _geno_last_ts = 0;")
            self._writeln("function _geno_frame(ts) {")
            self._indent()
            self._writeln(
                "const dt = _geno_last_ts === 0 ? 0.016 : (ts - _geno_last_ts) / 1000;"
            )
            self._writeln("_geno_last_ts = ts;")
            self._writeln(f"_geno_state = {entry_binding}['update'](_geno_state, dt);")
            self._writeln(f"{entry_binding}['render'](_geno_state);")
            self._writeln("_geno_clear_pressed_keys();")
            self._writeln("_geno_clear_mouse_clicked();")
            self._writeln("requestAnimationFrame(_geno_frame);")
            self._dedent()
            self._writeln("}")
            self._writeln("requestAnimationFrame(_geno_frame);")
        elif "main" in func_names:
            self._trace_end_of_body()
            self._current_module = entrypoint
            self._emit_entry_main_call(
                f"{entry_binding}['main']()",
                main_def,
                type_aliases=entrypoint_type_aliases,
                kind=(
                    classify_entrypoint_result(ep_program, dep_graph.parsed)
                    if ep_program
                    else EntrypointResultKind.MISSING
                ),
                esm=esm,
                node_host=node_host,
            )
            self._current_module = None

        marked_code = str(self.output.getvalue())
        user_code = self._finish_trace(marked_code, anchor_at)

        shared_formatters = self._render_shared_formatters()
        # The shaker reads the code without the trace table (see compile).
        if tree_shake:
            shake_input = TRACE_ANY_MARKER.sub("", marked_code)
            if shared_formatters:
                shake_input = shake_input + "\n" + shared_formatters
            prelude = _tree_shake_prelude(shake_input)
        else:
            prelude = JS_RUNTIME_PRELUDE

        self.output = StringIO()
        self._out_line = 0
        self._write(prelude)
        self._write("\n")
        shared_shapes = self._render_shared_fstring_shapes()
        if shared_shapes:
            self._write(shared_shapes)
        if shared_formatters:
            self._write(shared_formatters)
        self._write(_JS_GENERATED_CODE_MARKER)

        if self._track_source_map:
            prelude_lines = self._out_line
            self._mappings = [
                (out_line + prelude_lines, out_col, src_idx, src_line, src_col)
                for out_line, out_col, src_idx, src_line, src_col in self._mappings
            ]

        self._write(user_code)
        self._emit_function_assignments = False
        return str(self.output.getvalue())

    # =========================================================================
    # Runtime trace table (proposal 0018, section 9)
    # =========================================================================

    def _begin_trace(self, entry_filename: str | None) -> int:
        """Start the trace table of an entry or test build; returns the anchor's offset."""
        self._trace = TraceRecorder(
            entry_filename,
            absolute_paths=self.trace_absolute_paths,
        )
        anchor_at = self.output.tell()
        self._write(_JS_TRACE_ANCHOR_LINES)
        return anchor_at

    def _finish_trace(self, user_code: str, anchor_at: int) -> str:
        """Resolve the trace markers of *user_code* and fill in the table."""
        trace = self._trace
        self._trace = None
        if trace is None:
            return user_code
        resolved = trace.resolve(user_code, anchor_at, literal=_json.dumps)
        if "\0geno-trace" in resolved:
            raise JSCompileError("internal error: unresolved runtime trace marker")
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
        if _JS_TRACE_CALLEE.match(func):
            return func
        match = _JS_TRACE_MODULE_CALLEE.match(func)
        if match is not None:
            return self._mangle_name(match.group(1))
        return None

    def _trace_helper(self, code: str, location: SourceLocation | None) -> None:
        """Record the runtime helper compiled *code* starts by calling."""
        if self._trace is None:
            return
        match = _JS_TRACE_LEADING_HELPER.match(code)
        if match is not None and match.group(1) not in _JS_TRACE_UNRECORDED_HELPERS:
            self._trace_candidate(match.group(1), location)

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

    # =========================================================================
    # Output helpers
    # =========================================================================

    def _write(self, text: str) -> None:
        """Override to track line count for source maps."""
        if not self._mapping_buffer_depth and "\0geno-map:" in text:
            # A buffered arrow may be embedded after another multiline
            # expression. Resolve its mappings only once the final placement
            # is known. Geno string literals escape NUL, so these markers
            # cannot be confused with user text.
            line = self._out_line
            previous = 0

            def resolve_mapping(match: _re.Match[str]) -> str:
                nonlocal line, previous
                line += text[previous : match.start()].count("\n")
                previous = match.end()
                src_idx, src_line, src_col = self._deferred_mappings[
                    int(match.group(1))
                ]
                self._mappings.append((line, 0, src_idx, src_line, src_col))
                return ""

            text = _re.sub(r"\x00geno-map:(\d+)\x00", resolve_mapping, text)
        super()._write(text)
        self._out_line += text.count("\n")

    def _emit_source_location(self, location) -> None:
        """Record a source map mapping for the current output line."""
        self._record_mapping(location)

    # -- Syntax token hooks (BaseCompiler) ------------------------------------

    def _if_open(self, cond: str) -> str:
        return f"if ({cond}) {{"

    def _else_open(self) -> str:
        return "} else {"

    def _while_open(self, cond: str) -> str:
        return f"while ({cond}) {{"

    def _for_open(self, var: str, iterable: str) -> str:
        # A same-scope Geno declaration can rebind the iteration variable.
        return f"for (let {var} of {iterable}) {{"

    def _return_stmt(self, value: str) -> str:
        return f"return {value};"

    def _statement_terminator(self) -> str:
        return ";"

    def _tuple_destructure_stmt(self, names_csv: str, value: str, mutable: bool) -> str:
        keyword = "let" if mutable else "const"
        return f"{keyword} [{names_csv}] = {value};"

    def _emit_block_close(self) -> None:
        self._writeln("}")

    # ----- Source map helpers ------------------------------------------------

    def _record_mapping(self, location) -> None:
        """Record a source map mapping for the current output line."""
        if not self._track_source_map or location is None or not location.filename:
            return
        fname = location.filename
        if fname not in self._source_index:
            self._source_index[fname] = len(self._source_files)
            self._source_files.append(fname)
        src_idx = self._source_index[fname]
        if self._mapping_buffer_depth:
            marker = len(self._deferred_mappings)
            self._deferred_mappings.append(
                (src_idx, location.line - 1, location.column - 1)
            )
            self.output.write(f"\0geno-map:{marker}\0")
            return
        # out_col 0, source line/col are 0-based in source maps
        self._mappings.append(
            (self._out_line, 0, src_idx, location.line - 1, location.column - 1)
        )

    def generate_source_map(
        self,
        out_file: str = "output.js",
        sources_content: dict[str, str] | None = None,
    ) -> str:
        """Generate a V3 source map JSON string."""
        if not self._track_source_map:
            raise RuntimeError(
                "Source map tracking is disabled; instantiate JSCompiler with "
                "track_source_map=True to generate a source map"
            )
        # Sort mappings by output line
        sorted_maps = sorted(self._mappings, key=lambda m: (m[0], m[1]))

        # Build the mappings string
        prev_out_line = 0
        prev_src_idx = 0
        prev_src_line = 0
        prev_src_col = 0
        prev_out_col = 0
        segments_by_line: dict[int, list[str]] = {}

        for out_line, out_col, src_idx, src_line, src_col in sorted_maps:
            if out_line not in segments_by_line:
                segments_by_line[out_line] = []

            # Reset out_col tracking per line
            if out_line != prev_out_line:
                prev_out_col = 0

            seg = _vlq_encode(out_col - prev_out_col)
            seg += _vlq_encode(src_idx - prev_src_idx)
            seg += _vlq_encode(src_line - prev_src_line)
            seg += _vlq_encode(src_col - prev_src_col)

            segments_by_line[out_line].append(seg)
            prev_out_line = out_line
            prev_out_col = out_col
            prev_src_idx = src_idx
            prev_src_line = src_line
            prev_src_col = src_col

        # Build the full mappings string (semicolons separate lines)
        max_line = max(segments_by_line.keys()) if segments_by_line else 0
        mapping_parts: list[str] = []
        for line_no in range(max_line + 1):
            segs = segments_by_line.get(line_no, [])
            mapping_parts.append(",".join(segs))
        mappings_str = ";".join(mapping_parts)

        # Build sources content array
        contents: list[str | None] = []
        if sources_content:
            for fname in self._source_files:
                contents.append(sources_content.get(fname))
        else:
            contents = [None] * len(self._source_files)

        source_map = {
            "version": 3,
            "file": out_file,
            "sources": self._source_files,
            "sourcesContent": contents,
            "mappings": mappings_str,
        }
        return _json.dumps(source_map)

    # =========================================================================
    # Type Definitions
    # =========================================================================

    def _compile_type_def(self, defn: TypeDef) -> None:
        self._writeln()
        self._record_mapping(defn.location)
        self._writeln(f"// Type: {defn.name}")
        formatter_names = {
            variant.name: self._fresh_temp() for variant in defn.variants
        }
        for variant in defn.variants:
            self._compile_variant(defn.name, variant, formatter_names[variant.name])
        scope = defn._json_constructor_scope or f".{defn.name}"
        if self._registers_json_constructors:
            for variant in defn.variants:
                self._writeln(
                    f"_GENO_JSON_CTORS.set({_json.dumps(scope + '.' + variant.name)}, "
                    f"{self._mangle_name(variant.name)});"
                )
        if self._shared_impl_table is not None:
            # A value carries its type's formatter (``_withGenoFormatter``).
            for formatter_name in formatter_names.values():
                self._writeln(
                    f"{self._shared_impl_table}.set({formatter_name}, "
                    f"{_json.dumps(scope)});"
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
                    mutable=False,
                )
                self._writeln(f"function {helper}() {{ return {compiled_default}; }}")
                self._writeln(
                    f"_GENO_FIELD_DEFAULTS.set("
                    f"{_json.dumps(scope + '.' + variant.name + '.' + field_name)}, "
                    f"{helper});"
                )
        for variant in defn.variants:
            self._compile_variant_formatter(
                defn, variant, formatter_names[variant.name]
            )
        self._writeln()

    def _compile_variant(
        self, type_name: str, variant: TypeVariant, formatter_name: str
    ) -> None:
        for index, (field_name, _) in enumerate(variant.fields):
            problem = _js_record_field_problem(field_name)
            if field_name in _JS_RESERVED or field_name == "_withGenoFormatter":
                problem = "cannot be represented safely by the JavaScript backend"
            if problem is not None:
                raise unrepresentable_field(
                    JSCompileError, type_name, variant, index, problem
                )
        function_name = self._mangle_name(variant.name)
        if variant.fields:
            params = ", ".join(name for name, _ in variant.fields)
            self._writeln(f"function {function_name}({params}) {{")
            self._indent()
            self._writeln(
                f"return _withGenoFormatter("
                f"{{ _tag: '{variant.name}', {params} }}, {formatter_name});"
            )
            self._dedent()
            self._writeln("}")
        else:
            self._writeln(
                f"function {function_name}() {{ "
                f"return _withGenoFormatter("
                f"{{ _tag: '{variant.name}' }}, {formatter_name}); "
                "}"
            )

    def _compile_variant_formatter(
        self, defn: TypeDef, variant: TypeVariant, formatter_name: str
    ) -> None:
        self._writeln(
            f"function {formatter_name}(value, seen, topLevel, writer = null) {{"
        )
        self._indent()
        bindings: dict[str, Type] = {name: TypeVar(name) for name in defn.type_params}
        active_type = UserType(
            defn.name,
            tuple(TypeVar(name) for name in defn.type_params),
            defn._json_constructor_scope,
        )
        fields = self._variant_fields(variant, bindings)
        field_shapes = ", ".join(
            "["
            + self._js_string_literal(name)
            + ", "
            + self._compile_fstring_shape(
                field_type, active_user_types=frozenset({active_type})
            )
            + "]"
            for name, field_type in fields
        )
        shape = (
            '["record", {'
            + self._js_string_literal(variant.name)
            + f": [{field_shapes}]}}]"
        )
        self._writeln(
            f"if (writer !== null) {{ writer.appendValue(value, {shape}, topLevel); return; }}"
        )
        if not variant.fields:
            self._writeln(f"return {self._js_string_literal(variant.name)};")
            self._dedent()
            self._writeln("}")
            return

        field_parts: list[str] = []
        for field_name, field_type in fields:
            field_value = self._compile_formatted_value(
                f"value.{field_name}",
                field_type,
                mode="stringify",
                top_level=False,
                active_user_types=frozenset({active_type}),
                seen_ref="seen",
            )
            field_parts.append(
                f"{self._js_string_literal(field_name + ': ')} + {field_value}"
            )

        joined_fields = (
            f" + {self._js_string_literal(', ')} + ".join(field_parts)
            if len(field_parts) > 1
            else field_parts[0]
        )
        self._writeln(
            f"return {self._js_string_literal(variant.name + '(')} + "
            f"{joined_fields} + {self._js_string_literal(')')};"
        )
        self._dedent()
        self._writeln("}")

    # =========================================================================
    # Function Definitions
    # =========================================================================

    # ``_compile_impl_def`` lives on ``BaseCompiler`` — we override only
    # the source-map hook below to record a mapping at the impl level
    # (Python does not, by design).  #622 slice 3.

    def _record_impl_def_location(self, defn: ImplDef) -> None:
        self._record_mapping(defn.location)

    # ``_emit_trait_dispatchers`` lives on ``BaseCompiler`` — both
    # backends share the iterate-and-chain scaffolding.  This subclass
    # only provides the JS-specific emission hooks below (#622).

    def _emit_receiver_name(self) -> str:
        if self._shared_impl_table is None:
            return "self_arg._tag"
        receiver = self._fresh_temp()
        self._writeln(
            f"const {receiver} = {self._shared_impl_table}.get("
            "self_arg[_GENO_FORMATTER]) ?? self_arg._tag;"
        )
        return receiver

    def _emit_shared_impl(self, key: str, mangled: str) -> None:
        self._writeln(f"{self._shared_impl_table}.set({key!r}, {mangled});")

    def _open_dispatcher(self, dispatcher: str) -> None:
        self._writeln(f"function {dispatcher}(self_arg, ...args) {{")

    def _emit_dispatcher_arm(
        self,
        receiver: str,
        *,
        is_first: bool,
        receivers: tuple[str, ...],
        mangled: str,
    ) -> None:
        names_js = ", ".join(f"{name!r}" for name in receivers)
        cond = "if" if is_first else "} else if"
        self._writeln(f"{cond} ([{names_js}].includes({receiver})) {{")
        self._indent()
        self._writeln(f"return {mangled}(self_arg, ...args);")
        self._dedent()

    def _emit_dispatcher_else(
        self, receiver: str, first_trait: str, method_name: str, *, has_arms: bool
    ) -> None:
        self._writeln("} else {" if has_arms else "{")
        self._indent()
        if self._shared_impl_table is not None:
            impl = self._fresh_temp()
            self._writeln(
                f"const {impl} = {self._shared_impl_table}.get("
                f"`{first_trait}.{method_name}.${{{receiver}}}`);"
            )
            self._writeln(f"if ({impl}) return {impl}(self_arg, ...args);")
        self._writeln(
            f"throw new Error("
            f"`No implementation of trait '{first_trait}' "
            f"for type ${{self_arg._tag}}`);"
        )
        self._dedent()
        self._writeln("}")

    def _close_dispatcher(self) -> None:
        # Trailing ``}`` closes the JS ``function`` body; the chain's
        # own closing ``}`` was already written by
        # ``_emit_dispatcher_else``.
        self._dedent()
        self._writeln("}")

    def _compile_function_def(self, defn: FunctionDef) -> None:
        """Compile a function definition to JavaScript.

        With a trace table, the function's host line range is recorded with
        its host and display names (proposal 0018, section 9).
        """
        trace = self._trace
        prev_pure_leaf = self._in_pure_leaf_function
        self._in_pure_leaf_function = (
            id(defn) in self._copy_elision_plan.pure_leaf_functions
        )
        try:
            if trace is None:
                self._compile_function_def_untraced(defn, None)
                if self._function_name_override is None:
                    # A copy of a generic function is the same source
                    # function: its examples are registered once.
                    self._register_examples(defn, self._mangle_name(defn.name))
                return
            index = trace.function(
                self._mangle_name(self._function_name_override or defn.name),
                self._function_display_name(defn),
            )
            enclosing = trace.stack
            trace.stack = []
            try:
                self._compile_function_def_untraced(defn, index)
            finally:
                trace.stack = enclosing
                self._write(trace.marker("D1", index))
            if self._function_name_override is None:
                self._register_examples(defn, self._mangle_name(defn.name))
        finally:
            self._in_pure_leaf_function = prev_pure_leaf

    def _compile_function_def_untraced(
        self, defn: FunctionDef, trace_index: int | None
    ) -> None:
        with self._naming_scope(defn):
            self._compile_scoped_function_def(defn, trace_index)

    def _compile_scoped_function_def(
        self, defn: FunctionDef, trace_index: int | None
    ) -> None:
        self._writeln()
        self._record_mapping(defn.location)
        trace = self._trace if trace_index is not None else None
        param_parts = []
        traced_default = False
        for p in defn.params:
            part = self._mangle_name(p.name)
            if p.default_value is not None:
                if trace is None:
                    part += f" = {self._compile_call_argument(p.default_value)}"
                else:
                    # Each default value is a statement of its own, located at
                    # the default expression and written on a line of its
                    # own, so a failure while evaluating it positions the
                    # callee there (proposal 0018, section 9).
                    statement = trace.statement(p.default_value.location)
                    trace.stack.append(statement)
                    try:
                        default = self._compile_call_argument(p.default_value)
                    finally:
                        trace.stack.pop()
                    indent = "    " * (self.indent_level + 1)
                    part = f"\n{trace.marker('S', statement)}{indent}{part} = {default}"
                    traced_default = True
            param_parts.append(part)
        params = "".join(
            part if not index else ("," if part.startswith("\n") else ", ") + part
            for index, part in enumerate(param_parts)
        )
        func_name = self._mangle_name(self._function_name_override or defn.name)
        async_prefix = "async " if is_async_execution_form(defn) else ""
        if trace_index is not None and self._trace is not None:
            # The range starts at the `function` line itself: the reporter
            # checks a frame's enclosing-function line against it.
            self._write(self._trace.marker("D0", trace_index))
            self._write(self._trace.marker("S", -1))
        tail_plan = self._tail_call_plan(defn, func_name)
        tail_form = self._tail_call_form(defn, tail_plan)
        # The trampoline's inner function takes the defaults: it runs every
        # logical call, and the outer function only passes arguments on.
        outer_params = (
            ", ".join(self._mangle_name(p.name) for p in defn.params)
            if tail_form == "trampoline"
            else params
        )
        if self._emit_function_assignments:
            self._writeln(
                f"var {func_name} = {async_prefix}function {func_name}({outer_params}) {{"
            )
        else:
            self._writeln(f"{async_prefix}function {func_name}({outer_params}) {{")
        if traced_default and trace is not None and tail_form != "trampoline":
            # The body's lines belong to no default value.
            self._write(trace.marker("S", -1))
        self._indent()

        saved_tail = (
            self._tail_loop_calls,
            self._tail_trampoline_calls,
            self._tail_params,
            self._tail_label,
            self._tail_carriers,
        )
        self._tail_loop_calls = {}
        self._tail_trampoline_calls = set()
        self._tail_params = defn.params
        self._tail_label = ""
        try:
            if defn.is_extern:
                self._compile_extern_body(defn)
            else:
                self._compile_function_interior(
                    defn, tail_plan, tail_form, params, traced_default
                )
        finally:
            (
                self._tail_loop_calls,
                self._tail_trampoline_calls,
                self._tail_params,
                self._tail_label,
                self._tail_carriers,
            ) = saved_tail
        self._dedent()
        self._writeln("};" if self._emit_function_assignments else "}")

    def _compile_extern_body(self, defn: FunctionDef) -> None:
        """An extern's body: the runtime checks ``ffi`` and calls the host.

        The module a binding names is required only when the call is allowed
        (proposal 0025).
        """
        if defn._extern_shapes is None:
            raise JSCompileError(f"Extern function '{defn.name}' was not type-checked")
        codec = defn._extern_shapes
        spec = (defn.extern_bindings or {}).get("js")
        binding = None if spec is None else list(js_binding(spec))
        arguments = ", ".join(self._mangle_name(p.name) for p in defn.params)
        types_json = _json.dumps(list(codec.types.items()), ensure_ascii=False)
        # Located at the declaration, as the interpreter locates the call.
        with self._traced_statement(defn.location):
            if defn.is_async:
                self._writeln(
                    f"return await _genoExternCallAsync({_json.dumps(defn.name)}, "
                    f"{_json.dumps(binding)}, [{arguments}], {_json.dumps(codec.params)}, "
                    f"{_json.dumps(codec.result)}, {types_json});"
                )
            else:
                self._writeln(
                    f"return _genoExternCall({_json.dumps(defn.name)}, "
                    f"{_json.dumps(binding)}, [{arguments}], {_json.dumps(codec.params)}, "
                    f"{_json.dumps(codec.result)}, {types_json});"
                )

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
        The last entry is the result's display shape: JavaScript values do
        not tell an Int from a Float, so a report renders them by type.
        """
        if self._example_spreads(defn, example):
            # A tuple is an array: the value is the argument list.
            arguments_thunk = f"() => {self._compile_expr(example.input_expr)}"
        else:
            arguments = ", ".join(
                self._compile_expr(argument)
                for argument in self._example_arguments(defn, example)
            )
            arguments_thunk = f"() => [{arguments}]"
        # An example of a generic function calls the copy its inputs choose,
        # as a call with them would (`show(2.0)` is the Float copy).
        instance = example._generic_instance
        if instance is not None:
            copy = self._spec_plan.lookup(instance, {}, self._current_module)
            if copy is not None:
                function_ref = self._mangle_name(copy)
        expected = "null"
        if example.output_expr is not None:
            expected = f"() => {self._compile_expr(example.output_expr)}"
        if instance is not None:
            bindings = dict(zip(instance.type_params, instance.type_args))
            result_type = self._declared_return_type(defn, bindings)
        else:
            result_type = self._declared_return_type(defn, {})
        shape = self._compile_example_shape(result_type)
        self._writeln(
            f"{TEST_REGISTRY_NAME}.push([{arguments_thunk}, {function_ref}, "
            f"{expected}, {shape}]);"
        )

    def _emit_test_block_case(self, function_ref: str) -> None:
        self._writeln(f"{TEST_REGISTRY_NAME}.push([null, {function_ref}, null, null]);")

    def _tail_call_plan(self, defn: FunctionDef, func_name: str) -> TailCallPlan | None:
        """The self tail calls of *defn* this backend runs in constant stack.

        An impl method is called through its trait's dispatcher, never by its
        own name. A call inside a specialized copy of a generic function that
        resolves to a different copy is an ordinary call of that copy.
        """
        if self._display_name_override is not None:
            return None
        plan = plan_tail_calls(defn)
        if plan is None:
            return None
        if any(self._compile_expr(call.function) != func_name for call in plan.calls):
            return None
        return plan

    @staticmethod
    def _tail_call_form(defn: FunctionDef, plan: TailCallPlan | None) -> str | None:
        """``"loop"``, ``"trampoline"`` or ``None`` (see TailCallPlan.form).

        A JavaScript default value is evaluated by the function's own
        parameter list, which the loop form enters once, so a tail call that
        leaves an argument to its default takes the trampoline.
        """
        if plan is None:
            return None
        if plan.form == "loop" and any(
            p.default_value is not None for p in defn.params
        ):
            names = [p.name for p in defn.params]
            for call in plan.calls:
                given = {arg.name for arg in call.arguments if arg.name}
                positional = sum(1 for arg in call.arguments if not arg.name)
                given.update([name for name in names if name not in given][:positional])
                if len(given) < len(names):
                    return "trampoline"
        return plan.form

    def _compile_function_interior(
        self,
        defn: FunctionDef,
        tail_plan: TailCallPlan | None,
        tail_form: str | None,
        params: str,
        traced_default: bool,
    ) -> None:
        """Emit everything of *defn* inside its `function` braces."""
        trace = self._trace
        async_prefix = "async " if is_async_execution_form(defn) else ""
        step = ""
        if tail_plan is not None and tail_form == "loop":
            # Nothing can observe that the parameters are reused: the body
            # is a loop, and a tail call assigns them and continues it.
            # The next call's arguments travel in variables of their own: a
            # `let` or a pattern inside the body may shadow a parameter's
            # name, and an assignment there would miss the parameter.
            self._tail_loop_calls = {id(call): call for call in tail_plan.calls}
            self._tail_label = self._fresh_temp()
            self._tail_carriers = [self._fresh_temp() for _ in defn.params]
            for carrier, param in zip(self._tail_carriers, defn.params):
                self._writeln(f"let {carrier} = {self._mangle_name(param.name)};")
            self._writeln(f"{self._tail_label}: while (true) {{")
            self._indent()
            for carrier, param in zip(self._tail_carriers, defn.params):
                self._writeln(f"{self._mangle_name(param.name)} = {carrier};")
        elif tail_plan is not None:
            # Each logical call is one call of this inner function, with its
            # own bindings; the loop below it runs them one after another.
            self._tail_trampoline_calls = tail_plan.trampoline_expressions()
            step = self._fresh_temp()
            self._writeln(f"function {step}({params}) {{")
            if traced_default and trace is not None:
                self._write(trace.marker("S", -1))
            self._indent()

        # Contract failures name the function, its parameters and the call's
        # argument values (proposal 0018); the values are rendered only once
        # a clause has failed.
        display_name = self._function_display_name(defn)
        param_names = [p.name for p in defn.params]
        param_refs = [self._mangle_name(p.name) for p in defn.params]
        # The body sees a type parameter as rigid (a TypeParam), which a
        # specialized copy's substitution replaces (`ident$g1` shows a Float
        # as `2.0`); the checker's recorded return type is the callers'
        # view, over inference variables no substitution reaches.
        type_bindings: dict[str, Type] = {
            name: TypeParam(name) for name in defn.type_params
        }
        param_shapes = [
            self._contract_display_shape(p._resolved_type, p.param_type, type_bindings)
            for p in defn.params
        ]

        has_ensures = any(
            not isinstance(ens.condition, BooleanLiteral) or not ens.condition.value
            for ens in defn.specs.ensures
        )
        # A top-level `let n = ...` reassigns parameter `n` itself, and the
        # ensures clauses see the reassigned value by design. Only such a
        # function keeps the call's arguments, so its failure still reports
        # the call; any other function renders its parameters at failure
        # time and pays nothing.
        call_refs = param_refs
        snapshot: str | None = None
        if has_ensures and self._direct_binding_names(defn.body) & set(param_names):
            snapshot = self._fresh_temp()
            self._writeln(f"const {snapshot} = [{', '.join(param_refs)}];")
            call_refs = [f"{snapshot}[{index}]" for index in range(len(param_refs))]

        # Requires checks
        for index, req in enumerate(defn.specs.requires):
            if isinstance(req.condition, BooleanLiteral):
                if req.condition.value:
                    continue
                raise JSCompileError(
                    f"`requires false` on {defn.name} makes the function uncallable"
                )
            # The check's lines are a statement located at the clause, so a
            # failure maps to the clause (proposal 0018, section 8).
            with self._traced_statement(req.condition.location):
                self._compile_requires_check(
                    defn,
                    req,
                    index,
                    (
                        display_name,
                        req.source_text,
                        param_names,
                        self._contract_values(param_refs, param_shapes),
                    ),
                )

        body_helper = self._fresh_temp() if has_ensures else ""
        if has_ensures:
            self._writeln(f"{async_prefix}function {body_helper}() {{")
            self._indent()

        self._writeln("try {")
        self._indent()
        if defn.body:
            with self._function_scope((p.name for p in defn.params), defn.body):
                for stmt in defn.body:
                    self._compile_statement(stmt)
        self._dedent()
        self._writeln("} catch (__geno_pr__) {")
        self._indent()
        self._writeln(
            "if (__geno_pr__ instanceof _PropagateReturn) return __geno_pr__.value;"
        )
        self._writeln("throw __geno_pr__;")
        self._dedent()
        self._writeln("}")

        if has_ensures:
            self._dedent()
            self._writeln("}")
            await_body = "await " if is_async_execution_form(defn) else ""
            result_name = self._fresh_temp()
            self._writeln(f"const {result_name} = {await_body}{body_helper}();")
            check = ""
            if tail_plan is not None and tail_plan.snapshots:
                # Each logical call has its own check (TailCallPlan.snapshots):
                # a call that ends in a tail call is checked later, with the
                # result.
                check = self._fresh_temp()
                self._writeln(f"function {check}({result_name}) {{")
                self._indent()
            elif tail_plan is not None:
                # Every call's check would compute the same thing: the last
                # call's check stands for those a tail call replaced.
                self._writeln(
                    f"if ({result_name} instanceof _GenoTailCall) return {result_name};"
                )
            result_shape = self._compile_fstring_shape(
                self._declared_return_type(defn, type_bindings)
            )
            shown_result = (result_name, result_shape)
            checked = (
                self._contract_values(param_refs, param_shapes)
                if snapshot is not None
                else None
            )
            for index, ens in enumerate(defn.specs.ensures):
                if isinstance(ens.condition, BooleanLiteral):
                    if ens.condition.value:
                        continue
                    raise JSCompileError(
                        f"`ensures false` on {defn.name} makes the function unusable"
                    )
                with self._traced_statement(ens.condition.location):
                    self._compile_ensures_check(
                        defn,
                        ens,
                        index,
                        result_name,
                        (
                            display_name,
                            ens.source_text,
                            param_names,
                            self._contract_values(call_refs, param_shapes),
                        ),
                        shown_result,
                        checked,
                    )
            if check:
                self._dedent()
                self._writeln("}")
                self._writeln(f"if ({result_name} instanceof _GenoTailCall) {{")
                self._indent()
                self._writeln(f"{result_name}.ensures = {check};")
                self._writeln(f"return {result_name};")
                self._dedent()
                self._writeln("}")
                self._writeln(f"{check}({result_name});")
            self._writeln(f"return {result_name};")

        if tail_plan is not None and tail_form == "loop":
            # A body that ends without a tail call ends the function.
            self._writeln("return;")
            self._dedent()
            self._writeln("}")
        elif tail_plan is not None:
            self._dedent()
            self._writeln("}")
            outcome = self._fresh_temp()
            arguments = ", ".join(self._mangle_name(p.name) for p in defn.params)
            self._writeln(f"let {outcome} = {step}({arguments});")
            waiting = ""
            if tail_plan.snapshots:
                waiting = self._fresh_temp()
                self._writeln(f"const {waiting} = [];")
            self._writeln(f"while ({outcome} instanceof _GenoTailCall) {{")
            self._indent()
            if waiting:
                self._writeln(f"{waiting}.push({outcome}.ensures);")
            self._writeln(f"{outcome} = {step}(...{outcome}.arguments);")
            self._dedent()
            self._writeln("}")
            if waiting:
                # Every replaced call returns this result: innermost first.
                self._writeln(
                    f"while ({waiting}.length > 0) {waiting}.pop()({outcome});"
                )
            self._writeln(f"return {outcome};")

    def _tail_call_order(self, call: FunctionCall) -> list[CallArg | None]:
        """A self tail call's argument for each parameter in order.

        ``None`` stands for a parameter the call leaves to its default.
        """
        names = [p.name for p in self._tail_params]
        ordered: list[CallArg | None]
        if any(arg.name for arg in call.arguments):
            ordered = self._reorder_call_args_for_compile(call.arguments, names)
        else:
            ordered = list(call.arguments)
        return ordered + [None] * (len(names) - len(ordered))

    def _tail_call_values(
        self, call: FunctionCall, ordered: list[CallArg | None] | None = None
    ) -> tuple[list[str], list[str]]:
        """A self tail call's arguments, bound in the order they are written.

        Returns ``(bindings, values)``: ``name = value`` pairs in source
        order, and for each parameter in order the binding's name, or
        ``undefined`` for one the call leaves to its default.
        """
        if ordered is None:
            ordered = self._tail_call_order(call)
        temporaries = {id(arg): self._fresh_temp() for arg in call.arguments}
        bindings = [
            f"{temporaries[id(arg)]} = {self._compile_call_argument(arg.value)}"
            for arg in call.arguments
        ]
        values = [
            "undefined" if arg is None else temporaries[id(arg)] for arg in ordered
        ]
        return bindings, values

    def _compile_tail_loop_call(self, call: FunctionCall) -> None:
        """Assign the parameters for the next logical call and start it."""
        bindings, values = self._tail_call_values(call)
        carriers = dict(zip(values, self._tail_carriers))
        # In the order written; each value still reads this call's bindings.
        for binding in bindings:
            name, value = binding.split(" = ", 1)
            self._writeln(f"{carriers[name]} = {value};")
        self._writeln(f"continue {self._tail_label};")

    def _compile_tail_trampoline_call(self, call: FunctionCall) -> str:
        """The `_GenoTailCall` that asks the trampoline for the next call."""
        ordered = self._tail_call_order(call)
        written = [arg for arg in ordered if arg is not None]
        if all(a is b for a, b in zip(call.arguments, written)):
            # Written in parameter order: the values evaluate in place.
            values = [
                "undefined" if arg is None else self._compile_call_argument(arg.value)
                for arg in ordered
            ]
            return f"new _GenoTailCall({', '.join(values)})"
        bindings, values = self._tail_call_values(call, ordered)
        while values and values[-1] == "undefined":
            values.pop()
        parameters = ", ".join(binding.split(" = ", 1)[0] for binding in bindings)
        sources = ", ".join(binding.split(" = ", 1)[1] for binding in bindings)
        return f"(({parameters}) => new _GenoTailCall({', '.join(values)}))({sources})"

    def _compile_requires_check(
        self,
        defn: FunctionDef,
        req: RequiresClause,
        index: int,
        described: tuple[str, str | None, list[str], str],
    ) -> None:
        """Emit the check of one ``requires`` clause at function entry."""
        with self._block_scope(p.name for p in defn.params):
            cond = self._compile_expr(req.condition)
        cond = self._contract_condition(
            req.condition,
            cond,
            self._contract_violation_call("requires", "propagate", index, *described),
        )
        self._writeln(f"if (!({cond})) {{")
        self._indent()
        self._writeln(
            "throw "
            + self._contract_violation_call("requires", "false", index, *described)
            + ";"
        )
        self._dedent()
        self._writeln("}")

    def _compile_ensures_check(
        self,
        defn: FunctionDef,
        ens: EnsuresClause,
        index: int,
        result_name: str,
        described: tuple[str, str | None, list[str], str],
        shown_result: tuple[str, str],
        checked: str | None,
    ) -> None:
        """Emit the check of one ``ensures`` clause after the body ran."""
        # Limit the implicit result binding to the contract, while allowing
        # lambdas inside it to shadow that binding normally.
        with self._block_scope([*(p.name for p in defn.params), "result"]):
            self._js_block_scopes[-1].overrides["result"] = result_name
            cond = self._compile_expr(ens.condition)
        cond = self._contract_condition(
            ens.condition,
            cond,
            self._contract_violation_call(
                "ensures",
                "propagate",
                index,
                *described,
                result=shown_result,
                checked=checked,
            ),
        )
        self._writeln(f"if (!({cond})) {{")
        self._indent()
        self._writeln(
            "throw "
            + self._contract_violation_call(
                "ensures",
                "false",
                index,
                *described,
                result=shown_result,
                checked=checked,
            )
            + ";"
        )
        self._dedent()
        self._writeln("}")

    def _contract_condition(
        self, condition: Expression, compiled: str, violation: str
    ) -> str:
        """Evaluate a contract clause that uses ``?``; return what to test.

        A ``?`` that propagates inside a ``requires`` or ``ensures`` clause
        would otherwise be caught by the function's own ``?`` handler (or a
        caller's) and silently return; like the interpreter, it is a
        contract violation (*violation*, the expression that builds it). A
        clause without a ``?`` of its own is tested as compiled.
        """
        if not self._contains_propagate(condition):
            return compiled
        value = self._fresh_temp()
        caught = self._fresh_temp()
        self._writeln(f"let {value};")
        self._writeln("try {")
        self._indent()
        self._writeln(f"{value} = {compiled};")
        self._dedent()
        self._writeln(f"}} catch ({caught}) {{")
        self._indent()
        self._writeln(f"if ({caught} instanceof _PropagateReturn) throw {violation};")
        self._writeln(f"throw {caught};")
        self._dedent()
        self._writeln("}")
        return value

    def _contract_display_shape(
        self,
        checked_type: Type | None,
        annotation: object,
        bindings: dict[str, Type],
    ) -> str:
        """The display shape of a contract argument or result (a JS literal).

        JavaScript values do not tell an Int from a Float or a tuple from a
        list, so a contract failure renders them through the f-string
        writer with the static shape, as ``to_string`` does (``2.0``,
        ``(1, "x")``). The checked type is used when the checker recorded
        one.
        """
        if checked_type is None:
            checked_type = self._annotation_to_type(annotation, bindings)
        return self._compile_fstring_shape(checked_type)

    @staticmethod
    def _contract_values(refs: list[str], shapes: list[str]) -> str:
        """A JS array of ``[value, shape]`` pairs for the values *refs*."""
        return (
            "["
            + ", ".join(f"[{ref}, {shape}]" for ref, shape in zip(refs, shapes))
            + "]"
        )

    def _contract_violation_call(
        self,
        clause: str,
        reason: str,
        index: int,
        function: str,
        clause_text: str | None,
        names: list[str],
        values: str,
        *,
        result: tuple[str, str] | None = None,
        checked: str | None = None,
    ) -> str:
        """The prelude call that builds a contract violation (proposal 0018).

        *values* and *checked* are JS arrays of ``[value, shape]`` pairs
        (``_contract_values``); *result* is the ``ensures`` result's
        expression and display shape. Every text is an escaped JS string
        literal, never template text, so a clause containing `${`,
        backticks, quotes or backslashes is safe. The call returns the
        error; the ``throw`` stays in the Geno function's own frame.
        """
        literal = self._js_string_literal
        parts = [
            literal(clause),
            literal(reason),
            str(index),
            literal(function),
            "null" if clause_text is None else literal(clause_text),
            "[" + ", ".join(literal(name) for name in names) + "]",
            values,
        ]
        if result is not None:
            parts += ["true", *result]
        elif checked is not None:
            parts += ["false", "undefined", "null"]
        if checked is not None:
            parts.append(checked)
        return f"_genoContractViolation({', '.join(parts)})"

    def _compile_specializations(self, defn: FunctionDef) -> None:
        """Emit each planned copy of a generic function."""
        if not defn.type_params:
            return
        for spec in self._spec_plan.specializations(self._current_module, defn.name):
            previous = (self._type_subst, self._function_name_override)
            self._type_subst = spec.subst
            self._function_name_override = spec.export_name
            try:
                self._compile_function_def(defn)
            finally:
                self._type_subst, self._function_name_override = previous

    def _module_member(self, module_object: str, name: str) -> str:
        return f"{module_object}[{name!r}]"

    def _function_copies(self, module: str, name: str) -> list[str]:
        specs = self._spec_plan.specializations(module, name)
        return [spec.export_name for spec in specs]

    def _specialized_name(self, expr: Expression) -> str | None:
        """Name of the generic function copy *expr* refers to, if not the base."""
        instance = getattr(expr, "_generic_instance", None)
        if instance is None:
            return None
        return self._spec_plan.lookup(instance, self._type_subst, self._current_module)

    def _static_type(self, type_: Type | None) -> Type | None:
        """A static type with the current copy's type arguments substituted."""
        if type_ is None or not self._type_subst:
            return type_
        return substitute_type_params(type_, self._type_subst)

    def _expr_static_type(self, expr: Expression) -> Type | None:
        return self._static_type(getattr(expr, "_resolved_type", None))

    def _is_int_expr(self, expr: Expression) -> bool:
        """Whether *expr* is statically an Int in the code being emitted.

        A `Num` type parameter left after substitution is an Int: every
        instantiation that makes it a Float compiles its own copy.
        """
        type_ = self._expr_static_type(expr)
        if isinstance(type_, TypeParam):
            return type_.has_bound("Num")
        return isinstance(type_, IntType)

    def _is_numeric_expr(self, expr: Expression) -> bool:
        type_ = self._expr_static_type(expr)
        if isinstance(type_, TypeParam):
            return type_.has_bound("Num")
        return isinstance(type_, (IntType, FloatType))

    def _arithmetic_function(self, expr: Identifier) -> str | None:
        """The runtime function for an arithmetic builtin called or passed as *expr*.

        A JavaScript number does not say whether it is an Int or a Float, so
        the operand types recorded by the type checker decide.
        """
        functions = _ARITHMETIC_FUNCTIONS.get(expr._resolved_builtin_name or "")
        type_ = self._static_type(expr._expected_runtime_type)
        if functions is None or not isinstance(type_, FuncType):
            return None
        for_int, for_float = functions
        name = for_int
        for operand in type_.param_types:
            if isinstance(operand, FloatType):
                name = for_float
            elif not isinstance(operand, IntType) and not (
                isinstance(operand, TypeParam) and operand.has_bound("Num")
            ):
                return None
        return name

    # =========================================================================
    # Statements
    # =========================================================================

    def _compile_statement(self, stmt: Statement) -> None:
        """Compile a statement to JavaScript.

        With a trace table (proposal 0018), every statement kind is recorded,
        so a runtime failure maps back to the statement that raised it.
        """
        if self._trace is None:
            self._compile_statement_untraced(stmt)
            return
        with self._traced_statement(stmt.location):
            self._compile_statement_untraced(stmt)

    def _compile_statement_untraced(self, stmt: Statement) -> None:
        self._record_mapping(stmt.location)
        if self._tail_loop_calls:
            value: Expression | None = None
            if isinstance(stmt, ReturnStatement):
                value = stmt.value
            elif isinstance(stmt, ExpressionStatement):
                value = stmt.expression
            tail_call = self._tail_loop_calls.get(id(value))
            if tail_call is not None:
                self._compile_tail_loop_call(tail_call)
                return
        elif (
            self._tail_trampoline_calls
            and isinstance(stmt, ExpressionStatement)
            and id(stmt.expression) in self._tail_trampoline_calls
        ):
            # The call a `Unit` function ends with: hand it to the trampoline.
            self._writeln(f"return {self._compile_expr(stmt.expression)};")
            return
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
            self._writeln("break;")
        elif isinstance(stmt, ContinueStatement):
            self._writeln("continue;")
        elif isinstance(stmt, ExpressionStatement):
            self._writeln(f"{self._compile_expr(stmt.expression)};")
        elif isinstance(stmt, AssertStatement):
            # Only a `test` block has one, and only a test-harness build
            # compiles those (proposal 0024).
            condition = self._compile_expr(stmt.expression)
            self._writeln(f'if (!({condition})) throw new Error("Assertion failed");')
        else:
            raise JSCompileError(f"Unsupported statement type: {type(stmt).__name__}")

    def _js_string_literal(self, value: str) -> str:
        return f'"{self._escape_js_string(value)}"'

    def _annotation_to_type(
        self,
        type_annot: object,
        bindings: dict[str, Type] | None = None,
        type_aliases: dict[str, TypeAlias] | None = None,
    ) -> Type | None:
        bindings = bindings or {}
        aliases = self.type_aliases if type_aliases is None else type_aliases

        if isinstance(type_annot, SimpleType):
            if not type_annot.type_params and type_annot.name in bindings:
                return bindings[type_annot.name]

            params = [
                converted if converted is not None else AnyType()
                for converted in (
                    self._annotation_to_type(param, bindings, aliases)
                    for param in type_annot.type_params
                )
            ]

            if type_annot.name == "Int" and not params:
                return IntType()
            if type_annot.name == "Float" and not params:
                return FloatType()
            if type_annot.name == "Bool" and not params:
                return BoolType()
            if type_annot.name == "String" and not params:
                return StringType()
            if type_annot.name == "Bytes" and not params:
                return BytesType()
            if type_annot.name == "Unit" and not params:
                return UnitType()
            if type_annot.name == "List" and params:
                return ListType(params[0])
            if type_annot.name == "Array" and params:
                return ArrayType(params[0])
            if type_annot.name == "Option" and params:
                return OptionType(params[0])
            if type_annot.name == "Result" and len(params) >= 2:
                return ResultType(params[0], params[1])
            if type_annot.name == "Tuple" and params:
                return TupleType(tuple(params))
            if type_annot.name == "Async" and params:
                return AsyncType(params[0])
            if type_annot.name == "Map" and len(params) >= 2:
                return MapType(params[0], params[1])
            if type_annot.name == "MutableMap" and len(params) >= 2:
                return MutableMapType(params[0], params[1])
            if type_annot.name == "Vec" and params:
                return VecType(params[0])
            if type_annot.name == "Set" and params:
                return SetType(params[0])

            alias_def = aliases.get(type_annot.name)
            if alias_def is not None:
                alias_bindings = dict(bindings)
                alias_bindings.update(
                    {
                        name: params[index]
                        for index, name in enumerate(alias_def.type_params)
                        if index < len(params)
                    }
                )
                return self._annotation_to_type(
                    alias_def.target_type, alias_bindings, aliases
                )

            if not type_annot.type_params:
                return UserType(type_annot.name)
            return UserType(type_annot.name, tuple(params))

        if isinstance(type_annot, ASTFunctionType):
            return None

        return None

    def _variant_field_types(
        self, resolved_type: Type
    ) -> dict[str, list[tuple[str, Type | None]]] | None:
        if isinstance(resolved_type, OptionType):
            return {
                "Some": [("value", resolved_type.value_type)],
                "None": [],
            }

        if isinstance(resolved_type, ResultType):
            return {
                "Ok": [("value", resolved_type.ok_type)],
                "Err": [("error", resolved_type.err_type)],
            }

        if isinstance(resolved_type, UserType):
            type_def = (
                self._scoped_type_defs.get(resolved_type.definition_scope)
                if resolved_type.definition_scope
                else self.type_defs.get(resolved_type.name)
            )
            if type_def is None:
                return None

            bindings = dict(zip(type_def.type_params, resolved_type.type_args))
            return {
                variant.name: self._variant_fields(variant, bindings)
                for variant in type_def.variants
            }

        return None

    def _variant_fields(
        self, variant: TypeVariant, bindings: dict[str, Type]
    ) -> list[tuple[str, Type | None]]:
        """The fields of *variant* and their types.

        The checker resolved the types where the variant is defined; its
        annotations can name other types in the module being compiled.
        """
        names = [name for name, _annotation in variant.fields]
        if variant._field_types is not None:
            return [
                (name, _bind_type_params(type_, bindings))
                for name, type_ in zip(names, variant._field_types)
            ]
        return [
            (name, self._annotation_to_type(annotation, bindings))
            for name, annotation in variant.fields
        ]

    def _declared_return_type(
        self, defn: FunctionDef, bindings: dict[str, Type]
    ) -> Type | None:
        """The return type of *defn* with its type parameters bound."""
        checked = defn.__dict__.get("_resolved_return_type")
        if isinstance(checked, Type):
            return _bind_type_params(checked, bindings)
        return self._annotation_to_type(defn.return_type, bindings)

    def _compile_runtime_formatted_value(
        self,
        value_ref: str,
        *,
        mode: str,
        top_level: bool,
        seen_ref: str | None = None,
    ) -> str:
        if seen_ref is not None:
            top_level_js = "true" if top_level else "false"
            return f"_stringifyValue({value_ref}, {seen_ref}, {top_level_js})"

        if mode == "display":
            if top_level:
                return (
                    f'((typeof {value_ref} === "string") ? '
                    f"{value_ref} : _formatValue({value_ref}))"
                )
            return f"_formatValue({value_ref})"

        if top_level:
            return f"to_string({value_ref})"

        return f"_stringifyValue({value_ref}, undefined, false)"

    def _compile_variant_formatted_value(
        self,
        value_ref: str,
        variants: dict[str, list[tuple[str, Type | None]]],
        *,
        mode: str,
        active_user_types: frozenset[UserType],
        seen_ref: str | None = None,
        fallback_seen_ref: str | None = None,
    ) -> str:
        cases: list[str] = []
        for variant_name, fields in variants.items():
            if not fields:
                rendered = f"_formatValue({value_ref})"
            else:
                field_parts = []
                for field_name, field_type in fields:
                    field_value = self._compile_formatted_value(
                        f"{value_ref}.{field_name}",
                        field_type,
                        mode=mode,
                        top_level=False,
                        active_user_types=active_user_types,
                        seen_ref=seen_ref,
                    )
                    field_parts.append(
                        f"{self._js_string_literal(field_name + ': ')} + {field_value}"
                    )
                joined_fields = (
                    f" + {self._js_string_literal(', ')} + ".join(field_parts)
                    if len(field_parts) > 1
                    else field_parts[0]
                )
                rendered = (
                    f"{self._js_string_literal(variant_name + '(')} + "
                    f"{joined_fields} + "
                    f"{self._js_string_literal(')')}"
                )
            cases.append(
                f"case {self._js_string_literal(variant_name)}: return {rendered};"
            )

        fallback = self._compile_runtime_formatted_value(
            value_ref,
            mode=mode,
            top_level=False,
            seen_ref=seen_ref if fallback_seen_ref is None else fallback_seen_ref,
        )
        return (
            "(() => { "
            f"switch ({value_ref}._tag) {{ "
            + " ".join(cases)
            + f" default: return {fallback}; "
            + "} })()"
        )

    def _compile_formatted_value(
        self,
        value_ref: str,
        resolved_type: Type | None,
        *,
        mode: str,
        top_level: bool,
        active_user_types: frozenset[UserType] = frozenset(),
        seen_ref: str | None = None,
    ) -> str:
        resolved_type = self._static_type(resolved_type)
        if resolved_type is None or isinstance(
            resolved_type, (AnyType, TypeVar, TypeParam)
        ):
            return self._compile_runtime_formatted_value(
                value_ref, mode=mode, top_level=top_level, seen_ref=seen_ref
            )

        if isinstance(resolved_type, AsyncType):
            return self._js_string_literal("<async>")

        if isinstance(resolved_type, UnitType):
            return self._js_string_literal("()")

        if isinstance(resolved_type, BoolType):
            return f'({value_ref} ? "true" : "false")'

        if isinstance(resolved_type, StringType):
            if mode == "display" and top_level:
                return value_ref
            if mode == "stringify" and top_level:
                return value_ref
            if mode == "stringify":
                return f"_reprString({value_ref})"
            return f"_formatValue({value_ref})"

        if isinstance(resolved_type, BytesType):
            return f"_formatBytes({value_ref})"

        if isinstance(resolved_type, IntType):
            return f"_GENO_STRING({value_ref})"

        if isinstance(resolved_type, FloatType):
            return f"_formatFloat({value_ref})"

        if isinstance(resolved_type, ListType):
            item_var = self._fresh_temp()
            item_fmt = self._compile_formatted_value(
                item_var,
                resolved_type.element_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            return (
                f"{self._js_string_literal('[')} + "
                f"{value_ref}.map(({item_var}) => {item_fmt}).join("
                f"{self._js_string_literal(', ')}) + "
                f"{self._js_string_literal(']')}"
            )

        if isinstance(resolved_type, VecType):
            item_var = self._fresh_temp()
            item_fmt = self._compile_formatted_value(
                item_var,
                resolved_type.element_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            return (
                f"{self._js_string_literal('Vec([')} + "
                f"{value_ref}._elements.map(({item_var}) => {item_fmt}).join("
                f"{self._js_string_literal(', ')}) + "
                f"{self._js_string_literal('])')}"
            )

        if isinstance(resolved_type, ArrayType):
            item_var = self._fresh_temp()
            item_fmt = self._compile_formatted_value(
                item_var,
                resolved_type.element_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            return (
                f"{self._js_string_literal('Array([')} + "
                f"{value_ref}._elements.map(({item_var}) => {item_fmt}).join("
                f"{self._js_string_literal(', ')}) + "
                f"{self._js_string_literal('])')}"
            )

        if isinstance(resolved_type, SetType):
            item_var = self._fresh_temp()
            item_fmt = self._compile_formatted_value(
                item_var,
                resolved_type.element_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            return (
                f"{self._js_string_literal('Set({')} + "
                f"[...{value_ref}._data.values()].sort(_compareGenoValues)"
                f".map(({item_var}) => {item_fmt}).join("
                f"{self._js_string_literal(', ')}) + "
                f"{self._js_string_literal('})')}"
            )

        if isinstance(resolved_type, MapType):
            entry_var = self._fresh_temp()
            key_fmt = self._compile_formatted_value(
                f"{entry_var}[0]",
                resolved_type.key_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            value_fmt = self._compile_formatted_value(
                f"{entry_var}[1]",
                resolved_type.value_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            return (
                f"{self._js_string_literal('{')} + "
                f"[...{value_ref}.entries()].map(({entry_var}) => "
                f"{key_fmt} + {self._js_string_literal(': ')} + {value_fmt}"
                f").join({self._js_string_literal(', ')}) + "
                f"{self._js_string_literal('}')}"
            )

        if isinstance(resolved_type, MutableMapType):
            entry_var = self._fresh_temp()
            key_fmt = self._compile_formatted_value(
                f"{entry_var}[0]",
                resolved_type.key_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            value_fmt = self._compile_formatted_value(
                f"{entry_var}[1]",
                resolved_type.value_type,
                mode=mode,
                top_level=False,
                active_user_types=active_user_types,
                seen_ref=seen_ref,
            )
            return (
                f"{self._js_string_literal('MutableMap({')} + "
                f"[...{value_ref}._data.entries()].map(({entry_var}) => "
                f"{key_fmt} + {self._js_string_literal(': ')} + {value_fmt}"
                f").join({self._js_string_literal(', ')}) + "
                f"{self._js_string_literal('})')}"
            )

        if isinstance(resolved_type, TupleType):
            if not resolved_type.element_types:
                return self._js_string_literal("()")
            elements = [
                self._compile_formatted_value(
                    f"{value_ref}[{index}]",
                    element_type,
                    mode=mode,
                    top_level=False,
                    active_user_types=active_user_types,
                    seen_ref=seen_ref,
                )
                for index, element_type in enumerate(resolved_type.element_types)
            ]
            if len(elements) == 1:
                return (
                    f"{self._js_string_literal('(')} + "
                    f"{elements[0]} + "
                    f"{self._js_string_literal(',)')}"
                )
            return (
                f"{self._js_string_literal('(')} + "
                + f" + {self._js_string_literal(', ')} + ".join(elements)
                + f" + {self._js_string_literal(')')}"
            )

        variant_active_user_types = active_user_types
        if isinstance(resolved_type, UserType):
            if outgrows_instances(resolved_type, active_user_types):
                return self._compile_runtime_formatted_value(
                    value_ref, mode=mode, top_level=top_level, seen_ref=seen_ref
                )
            shared_fmt = self._shared_formatters
            if shared_fmt is not None:
                # One function serves both modes: they differ only at the top
                # level of a value whose type is not a user type.
                shared_key = (self._current_module, resolved_type)
                existing_fmt = shared_fmt.get(shared_key)
                if existing_fmt is not None:
                    return f"{existing_fmt[0]}({value_ref}, {seen_ref or 'undefined'})"
                variants = self._variant_field_types(resolved_type)
                if variants is not None:
                    fn_name = self._fresh_temp()
                    v_var = self._fresh_temp()
                    s_var = self._fresh_temp()
                    ns_var = self._fresh_temp()
                    # Reserve before recursing so mutually recursive types call fn_name.
                    shared_fmt[shared_key] = (fn_name, "")
                    body = self._compile_variant_formatted_value(
                        v_var,
                        variants,
                        mode="stringify",
                        active_user_types=active_user_types | {resolved_type},
                        seen_ref=ns_var,
                        fallback_seen_ref=s_var,
                    )
                    fn_def = (
                        f"function {fn_name}({v_var}, {s_var}) {{ "
                        f"let {ns_var} = {s_var}; "
                        f"if ({v_var} !== null && typeof {v_var} === 'object') {{ "
                        f"if ({s_var} && {s_var}.has({v_var})) "
                        f"return _stringifyValue({v_var}, {s_var}, false); "
                        f"{ns_var} = {s_var} ? new _GENO_SET({s_var}) : new _GENO_SET(); "
                        f"{ns_var}.add({v_var}); }} "
                        f"return {body}; }}"
                    )
                    shared_fmt[shared_key] = (fn_name, fn_def)
                    return f"{fn_name}({value_ref}, {seen_ref or 'undefined'})"
                return self._compile_runtime_formatted_value(
                    value_ref, mode=mode, top_level=top_level, seen_ref=seen_ref
                )
            if resolved_type in active_user_types:
                return self._compile_runtime_formatted_value(
                    value_ref, mode=mode, top_level=top_level, seen_ref=seen_ref
                )
            variant_active_user_types = active_user_types | {resolved_type}

        variants = self._variant_field_types(resolved_type)
        if variants is not None:
            return self._compile_variant_formatted_value(
                value_ref,
                variants,
                mode=mode,
                active_user_types=variant_active_user_types,
                seen_ref=seen_ref,
            )

        return self._compile_runtime_formatted_value(
            value_ref, mode=mode, top_level=top_level, seen_ref=seen_ref
        )

    def _formatter_argument(self, type_: Type | None) -> str:
        """A trailing argument that formats a *type_* value in a runtime error.

        Empty for a type whose values the runtime formats without help.
        """
        if type_ is None or isinstance(type_, (IntType, StringType, BoolType)):
            return ""
        if isinstance(type_, UserType) and not type_.type_args:
            return ""  # its constructors carry their formatter
        value = self._fresh_temp()
        formatted = self._compile_formatted_value(
            value, type_, mode="stringify", top_level=True
        )
        return f", ({value}) => {formatted}"

    def _err_formatter_argument(self, callee: Expression) -> str:
        """The `_formatter_argument` for a call that panics with an Err payload."""
        type_ = self._static_type(callee._expected_runtime_type)
        if callee._resolved_builtin_name not in (
            "result_unwrap",
            "result_expect",
        ) or not isinstance(type_, FuncType):
            return ""
        result_type = type_.param_types[0]
        if not isinstance(result_type, ResultType):
            return ""
        return self._formatter_argument(result_type.err_type)

    def _compile_formatted_expr(self, expr: Expression, *, mode: str) -> str:
        value = self._compile_expr(expr)
        temp = self._fresh_temp()
        resolved_type = getattr(expr, "_resolved_type", None)
        if not isinstance(resolved_type, Type):
            resolved_type = None
        formatted = self._compile_formatted_value(
            temp,
            resolved_type,
            mode=mode,
            top_level=True,
        )
        return f"(({temp}) => {formatted})({value})"

    def _compile_formatter_value(self, expr: Identifier) -> str | None:
        """`to_string`, `print` or `json_to_string` used as a function value.

        Such a function formats by the static type of its argument, so the
        value is a wrapper for the parameter type its context expects.
        ``None`` when the runtime function needs no such help.
        """
        name = expr._resolved_builtin_name
        type_ = self._static_type(expr._expected_runtime_type)
        if name not in ("to_string", "print", "json_to_string") or not isinstance(
            type_, FuncType
        ):
            return None
        param_type = type_.param_types[0]
        shape = self._compile_fstring_shape(param_type)
        if shape == "null":
            return None
        value = self._fresh_temp()
        if name == "json_to_string":
            func = self._builtin_reference(name)
            return f"(({value}) => {func}({value}, {shape}))"
        formatted = self._compile_formatted_value(
            value,
            param_type,
            mode="display" if name == "print" else "stringify",
            top_level=True,
        )
        func = (
            self._builtin_reference(name) if name == "print" else "_checkCollectionSize"
        )
        return f"(({value}) => {func}({formatted}))"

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
            with self._naming_scope(defn.value):
                value = self._compile_expr(defn.value)
            # Only builtins, which exist already: define them before use.
            self._emit_global_aliases()
            # Keep module identities distinct from all local/parameter names,
            # including references evaluated before a local shadow is bound.
            name = self._mangle_name(defn.name)
            identity = self._fresh_temp()
            self._active_module_bindings[defn.name] = identity
            value = self._bound_value(
                value, defn.value, defn.type_annotation, owns=False, mutable=False
            )
            self._writeln(f"const {name} = {value};")
            self._writeln(f"const {identity} = {name};")

    def _compile_let_statement(self, stmt: LetStatement) -> None:
        value = self._compile_expr(stmt.value)
        keyword = self._binding_keyword(stmt.name, "const")
        name = self._compiled_identifier_name(stmt.name)
        value = self._bound_value(
            value,
            stmt.value,
            stmt.type_annotation,
            owns=stmt._owns_value,
            mutable=False,
        )
        self._writeln(f"{keyword}{name} = {value};")

    def _compile_var_statement(self, stmt: VarStatement) -> None:
        value = self._compile_expr(stmt.value)
        keyword = self._binding_keyword(stmt.name, "let")
        name = self._compiled_identifier_name(stmt.name)
        value = self._bound_value(
            value,
            stmt.value,
            stmt.type_annotation,
            owns=stmt._owns_value,
            mutable=True,
        )
        self._writeln(f"{keyword}{name} = {value};")

    def _compile_tuple_destructure(self, stmt: TupleDestructureStatement) -> None:
        # Destructuring can combine new names with same-scope rebindings.
        # Evaluate the tuple once before installing any of its bindings.
        value = self._compile_expr(stmt.value)
        temporary = self._fresh_temp()
        self._writeln(f"const {temporary} = {value};")
        base_needs_copy = self._needs_deep_copy(
            stmt.value, stmt.type_annotation, mutable_binding=stmt.mutable
        )
        resolved = getattr(stmt.value, "_resolved_type", None)
        elem_types = resolved.element_types if isinstance(resolved, TupleType) else ()
        for index, name in enumerate(stmt.names):
            keyword = self._binding_keyword(name, "let" if stmt.mutable else "const")
            target = self._compiled_identifier_name(name)
            elem_needs_copy = base_needs_copy and (
                index >= len(elem_types)
                or self._copy_elision_plan.type_may_reach_mutation(elem_types[index])
            )
            rhs = self._bound_part(
                f"{temporary}[{index}]", elem_needs_copy, name in stmt._owning_names
            )
            self._writeln(f"{keyword}{target} = {rhs};")

    def _compile_pattern_destructure(self, stmt: PatternDestructureStatement) -> None:
        value = self._compile_expr(stmt.value)
        temporary = self._fresh_temp()
        self._writeln(f"const {temporary} = {value};")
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
            keyword = self._binding_keyword(name, "let" if stmt.mutable else "const")
            target = self._compiled_identifier_name(name)
            field_needs_copy = base_needs_copy and (
                type_hint is None
                or self._copy_elision_plan.annotation_may_reach_mutation(type_hint)
            )
            rhs = self._bound_part(
                access_expr, field_needs_copy, name in stmt._owning_names
            )
            self._writeln(f"{keyword}{target} = {rhs};")

    # ``_compile_{assign,index_assign}_statement`` live on ``BaseCompiler`` —
    # JS differs from Python only in the trailing ``;`` terminator, supplied
    # by ``_statement_terminator`` below.
    # #622 slice 2.

    def _compile_field_assign_statement(self, stmt: FieldAssignStatement) -> None:
        _validate_js_record_field_name(
            stmt.field_name,
            context="in field assignment",
        )
        value = None
        if stmt._value_first:
            self._hold_path_indices(stmt)
            value = self._hold_value(self._compile_written_value(stmt))
        root = stmt.target
        while isinstance(root, (FieldAccess, IndexAccess)):
            root = root.target
        if isinstance(root, Identifier) and isinstance(
            getattr(root, "_resolved_type", None), TupleType
        ):
            # The interpreter and compiled Python cannot write a tuple in
            # place: they rebind the variable to a rebuilt tuple, so a callee
            # holding the tuple keeps the old one. Copy the array first, so
            # this backend does the same.
            name = self._compile_expr(root)
            self._writeln(f"{name} = {name}.slice();")
        target = self._compile_write_target(stmt.target)
        if value is None:
            value = self._compile_written_value(stmt)
        self._writeln(f"{target}.{stmt.field_name} = {value};")

    def _compile_written_value(self, stmt: FieldAssignStatement) -> str:
        return self._snapshot_value(self._compile_expr(stmt.value), stmt.value)

    def _write_growth(
        self,
        operation: str,
        name: str,
        added: list[str],
        location: SourceLocation | None,
    ) -> None:
        self._trace_candidate("_checkCollectionKind", location)
        if operation == "insert":
            key, value = added
            known = self._builtin_reference("map_contains_key")
            self._writeln(
                f"if ({name}.size >= _MAX_COLLECTION_SIZE && !{known}({name}, {key})) "
                f'_checkCollectionKind("Map", {name}.size + 1);'
            )
            self._writeln(f"_mapSet({name}, {key}, {value});")
            return
        size = f"{name}.length + " + (
            "1" if operation == "append" else f"{added[0]}.length"
        )
        self._writeln(
            f'if ({size} > _MAX_COLLECTION_SIZE) _checkCollectionKind("List", {size});'
        )
        if operation == "append":
            self._writeln(f"{name}.push({added[0]});")
        else:
            item = self._fresh_temp()
            self._writeln(f"for (const {item} of {added[0]}) {name}.push({item});")

    def _hold_value(self, value: str) -> str:
        temporary = self._fresh_temp()
        self._writeln(f"const {temporary} = {value};")
        return temporary

    def _compile_write_target(self, expr: Expression) -> str:
        """Compile the value a field write lands in, unsharing its path.

        Each field or element on the path is replaced by its own copy before
        the write, as compiled Python does, so a value that was read from the
        same place earlier and handed to a callee or a loop variable does not
        change under it (#242).
        """
        if isinstance(expr, FieldAccess):
            _validate_js_record_field_name(
                expr.field_name, context="in field assignment"
            )
            parent = self._compile_write_target(expr.target)
            return f"_genoOwnField({parent}, {expr.field_name!r})"
        if isinstance(expr, IndexAccess):
            parent = self._compile_write_target(expr.target)
            index = self._compile_index(expr)
            return f"_genoOwnIndex({parent}, {index})"
        return self._compile_expr(expr)

    def _compile_match_statement(self, stmt: MatchStatement) -> None:
        scrutinee = self._compile_expr(stmt.scrutinee)
        scrutinee_var = self._fresh_temp()
        self._writeln(f"const {scrutinee_var} = {scrutinee};")

        has_guards = any(arm.guard is not None for arm in stmt.arms)

        if has_guards:
            # Use flag-based approach when guards are present
            matched_var = self._fresh_temp()
            self._writeln(f"let {matched_var} = false;")
            for arm in stmt.arms:
                cond, bindings = self._compile_pattern_condition(
                    arm.pattern, scrutinee_var
                )
                self._writeln(f"if (!{matched_var} && {cond}) {{")
                self._indent()
                with self._block_scope(
                    self._pattern_bound_names(arm.pattern), arm.body
                ):
                    # Repeated names keep the last binding, like the interpreter.
                    for var_name, expr in dict(bindings).items():
                        self._writeln(f"let {var_name} = {expr};")
                    if arm.guard is not None:
                        guard_code = self._compile_expr(arm.guard)
                        self._writeln(f"if ({guard_code}) {{")
                        self._indent()
                        if arm.body:
                            for s in arm.body:
                                self._compile_statement(s)
                        self._writeln(f"{matched_var} = true;")
                        self._dedent()
                        self._writeln("}")
                    else:
                        if arm.body:
                            for s in arm.body:
                                self._compile_statement(s)
                        self._writeln(f"{matched_var} = true;")
                self._dedent()
                self._writeln("}")
            self._writeln(f"if (!{matched_var}) {{")
            self._indent()
            self._writeln('throw new Error("No matching pattern");')
            self._dedent()
            self._writeln("}")
        else:
            # Simple if-else chain when no guards
            first = True
            for arm in stmt.arms:
                cond, bindings = self._compile_pattern_condition(
                    arm.pattern, scrutinee_var
                )
                if first:
                    self._writeln(f"if ({cond}) {{")
                    first = False
                else:
                    self._writeln(f"}} else if ({cond}) {{")
                self._indent()
                with self._block_scope(
                    self._pattern_bound_names(arm.pattern), arm.body
                ):
                    # Repeated names keep the last binding, like the interpreter.
                    for var_name, expr in dict(bindings).items():
                        self._writeln(f"let {var_name} = {expr};")
                    if arm.body:
                        for s in arm.body:
                            self._compile_statement(s)
                self._dedent()
            self._writeln("} else {")
            self._indent()
            self._writeln('throw new Error("No matching pattern");')
            self._dedent()
            self._writeln("}")

    # =========================================================================
    # Pattern matching
    # =========================================================================

    def _compile_pattern_condition(
        self, pattern: Pattern, scrutinee: str
    ) -> tuple[str, list[tuple[str, str]]]:
        bindings: list[tuple[str, str]] = []

        if isinstance(pattern, WildcardPattern):
            return ("true", bindings)

        if isinstance(pattern, VariablePattern):
            bindings.append((self._mangle_name(pattern.name), scrutinee))
            return ("true", bindings)

        if isinstance(pattern, LiteralPattern):
            value = pattern.value
            if isinstance(value, str):
                escaped = self._escape_js_string(value)
                value_str = f'"{escaped}"'
            elif isinstance(value, bool):
                value_str = "true" if value else "false"
            elif isinstance(value, int):
                if abs(value) > _MAX_SAFE_JS_INT:
                    raise JSCompileError(
                        "JavaScript backend only supports Int pattern literals "
                        "within the safe integer range"
                    )
                value_str = f"_checkCollectionSize({value})"
            elif isinstance(value, float):
                value_str = self._compile_float_literal(value)
            else:
                value_str = str(value)
            return (f"_valuesEqual({scrutinee}, {value_str})", bindings)

        if isinstance(pattern, ConstructorPattern):
            resolved_ctor = pattern._resolved_constructor or pattern.constructor
            if resolved_ctor == "None":
                cond = f"{scrutinee}._tag === 'None'"
            else:
                cond = f"{scrutinee}._tag === '{resolved_ctor}'"

            for i, subpat in enumerate(pattern.subpatterns):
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
                if sub_cond != "true":
                    cond = f"({cond}) && ({sub_cond})"
                bindings.extend(sub_bindings)

            return (cond, bindings)

        if isinstance(pattern, TuplePattern):
            # Tuples lower to plain JS arrays, so only the fixed arity is
            # checked here; the typechecker keeps lists and tuples apart.
            cond = (
                f"Array.isArray({scrutinee}) "
                f"&& {scrutinee}.length === {len(pattern.elements)}"
            )
            for i, elem_pat in enumerate(pattern.elements):
                sub_cond, sub_bindings = self._compile_pattern_condition(
                    elem_pat, f"{scrutinee}[{i}]"
                )
                if sub_cond != "true":
                    cond = f"({cond}) && ({sub_cond})"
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
                cond = (
                    f"Array.isArray({scrutinee}) && "
                    f"{scrutinee}.length >= {min_required}"
                )

                for i in range(fixed_before):
                    elem_access = f"{scrutinee}[{i}]"
                    sub_cond, sub_bindings = self._compile_pattern_condition(
                        pattern.elements[i], elem_access
                    )
                    if sub_cond != "true":
                        cond = f"({cond}) && ({sub_cond})"
                    bindings.extend(sub_bindings)

                rest_pat = pattern.elements[rest_index]
                if isinstance(rest_pat, RestPattern) and rest_pat.name is not None:
                    if fixed_after > 0:
                        bindings.append(
                            (
                                self._mangle_name(rest_pat.name),
                                f"{scrutinee}.slice({fixed_before}, {scrutinee}.length - {fixed_after})",
                            )
                        )
                    else:
                        bindings.append(
                            (
                                self._mangle_name(rest_pat.name),
                                f"{scrutinee}.slice({fixed_before})",
                            )
                        )

                for i in range(fixed_after):
                    pat_idx = rest_index + 1 + i
                    elem_access = f"{scrutinee}[{scrutinee}.length - {fixed_after - i}]"
                    sub_cond, sub_bindings = self._compile_pattern_condition(
                        pattern.elements[pat_idx], elem_access
                    )
                    if sub_cond != "true":
                        cond = f"({cond}) && ({sub_cond})"
                    bindings.extend(sub_bindings)
            else:
                cond = (
                    f"Array.isArray({scrutinee}) && "
                    f"{scrutinee}.length === {len(pattern.elements)}"
                )
                for i, elem_pat in enumerate(pattern.elements):
                    elem_access = f"{scrutinee}[{i}]"
                    sub_cond, sub_bindings = self._compile_pattern_condition(
                        elem_pat, elem_access
                    )
                    if sub_cond != "true":
                        cond = f"({cond}) && ({sub_cond})"
                    bindings.extend(sub_bindings)
            return (cond, bindings)

        raise JSCompileError(f"Unsupported pattern type: {type(pattern).__name__}")

    # =========================================================================
    # Expressions
    # =========================================================================

    def _compile_expr(self, expr: Expression) -> str:
        if isinstance(expr, IntegerLiteral):
            if abs(expr.value) > _MAX_SAFE_JS_INT:
                raise JSCompileError(
                    "JavaScript backend only supports Int literals within the "
                    "safe integer range"
                )
            return f"_checkCollectionSize({expr.value})"

        if isinstance(expr, FloatLiteral):
            return self._compile_float_literal(expr.value)

        if isinstance(expr, StringLiteral):
            escaped = self._escape_js_string(expr.value)
            return f'_checkCollectionSize("{escaped}")'

        if isinstance(expr, FStringExpr):
            return self._compile_fstring_expr(expr)

        if isinstance(expr, BooleanLiteral):
            return "true" if expr.value else "false"

        if isinstance(expr, Identifier):
            arithmetic = self._arithmetic_function(expr)
            if arithmetic is not None:
                return arithmetic
            if expr._resolved_builtin_name == "divide":
                raise JSCompileError(
                    "First-class divide requires a concrete Int or Float function type"
                )
            formatter = self._compile_formatter_value(expr)
            if formatter is not None:
                return formatter
            specialized = self._specialized_name(expr)
            if specialized is not None:
                return self._compiled_identifier_name(specialized)
            chosen = self._callee_reference(expr)
            if chosen is not None:
                return chosen
            return self._compile_variable_read(
                expr, self._compiled_identifier_name(expr.name)
            )

        if isinstance(expr, TypeIdentifier):
            if expr.name == "None":
                return "None_"
            variant = self._constructor_to_variant.get(expr.name)
            name = self._mangle_name(expr.name)
            if variant is not None and not variant.fields:
                return f"{name}()"
            return name

        if isinstance(expr, ListLiteral):
            return self._compile_sequence_literal(expr, "List")

        if isinstance(expr, MapLiteral):
            pairs = ", ".join(
                f"[{self._compile_expr(entry.key)}, {self._compile_expr(entry.value)}]"
                for entry in expr.entries
            )
            return f"_mapLiteral([{pairs}])"

        if isinstance(expr, BinaryOp):
            binary_code = self._compile_binary_op(expr)
            if self._trace is not None:
                self._trace_helper(binary_code, expr.location)
                if expr.operator == "%" and "_divZero()" in binary_code:
                    self._trace_candidate("_divZero", expr.location)
            return binary_code

        if isinstance(expr, UnaryOp):
            unary_code = self._compile_unary_op(expr)
            self._trace_helper(unary_code, expr.location)
            return unary_code

        if isinstance(expr, FunctionCall):
            return self._compile_function_call(expr)

        if isinstance(expr, PlaceholderExpr):
            return self._piped_values[-1]

        if isinstance(expr, IndexAccess):
            target = self._compile_expr(expr.target)
            index = self._compile_index(expr)
            self._trace_candidate("_safe_index", expr.location)
            target_type = self._expr_static_type(expr.target)
            show_key = (
                self._formatter_argument(target_type.key_type)
                if isinstance(target_type, MapType)
                else ""
            )
            return f"_safe_index({target}, {index}{show_key})"

        if isinstance(expr, FieldAccess):
            target = self._compile_member_target(expr.target)
            field_name = self._specialized_name(expr) or expr.field_name
            return f"get_field({target}, {field_name!r})"

        if isinstance(expr, Pipeline):
            return self._compile_pipeline(expr)

        if isinstance(expr, LambdaExpr):
            return self._compile_lambda(expr)

        if isinstance(expr, ConstructorCall):
            return self._compile_constructor_call(expr)

        if isinstance(expr, TupleExpr):
            if not expr.elements:
                return "null"
            return self._compile_sequence_literal(expr, "Tuple")

        if isinstance(expr, MatchExpr):
            return self._compile_match_expr(expr)

        if isinstance(expr, TypedHole):
            return f"null /* HOLE: ?{expr.name} */"

        if isinstance(expr, PropagateExpr):
            operand = self._compile_expr(expr.operand)
            return f"_propagate({operand})"

        if isinstance(expr, WithExpr):
            return cast(str, self._compile_with_expr(expr))

        if isinstance(expr, ListComprehension):
            var = self._mangle_name(expr.variable)
            iterable = self._compile_expr(expr.iterable)
            iter_temp = self._fresh_temp()
            result_temp = self._fresh_temp()
            item_temp = self._fresh_temp()
            with self._block_scope([expr.variable]):
                cond = (
                    self._compile_expr(expr.condition)
                    if expr.condition is not None
                    else None
                )
                elem = self._compile_expr(expr.element_expr)
            awaits = _awaits_directly([expr.element_expr, expr.condition])
            if expr.condition is not None or awaits:
                guard = f"if ({cond}) " if cond is not None else ""
                loop = (
                    f"{{ const {result_temp} = []; "
                    f"for (const {var} of {iter_temp}) {{ "
                    f"{guard}{{ const {item_temp} = {elem}; "
                    f"{self._list_growth_guard(result_temp)} "
                    f"{result_temp}.push({item_temp}); }} }} "
                    f"return {result_temp}; }}"
                )
                if awaits:
                    return f"(await (async ({iter_temp}) => {loop})({iterable}))"
                return f"(({iter_temp}) => {loop})({iterable})"
            return f"_checkValueSize(({iterable}).map(({var}) => {elem}))"

        if isinstance(expr, AwaitExpr):
            inner = self._compile_expr(expr.expr)
            self._trace_candidate(TRACE_AWAIT_KEY, expr.location)
            return f"(await {inner})"

        raise JSCompileError(f"Unsupported expression type: {type(expr).__name__}")

    def _compile_binary_op(self, expr: BinaryOp) -> str:
        if expr.operator == SLICE_OPERATOR:
            target = self._compile_expr(expr.left)
            start, stop = (
                "undefined" if bound is None else self._compile_expr(bound)
                for bound in slice_bounds(expr)
            )
            return f"_genoSlice({target}, {start}, {stop})"
        if expr.operator == FORMAT_OPERATOR:
            spec_text = cast(StringLiteral, expr.right).value
            try:
                spec = parse_format_spec(spec_text)
            except FormatSpecError as error:
                raise JSCompileError(str(error)) from error
            arguments = [
                self._compile_expr(expr.left),
                _json.dumps(expr._resolved_builtin_name),
                self._js_string_literal(spec.fill),
                _json.dumps(spec.align),
                _json.dumps(spec.sign),
                _json.dumps(spec.zero),
                str(spec.width),
                _json.dumps(spec.comma),
                _json.dumps(spec.precision),
                _json.dumps(spec.type),
            ]
            return f"_genoFormatSpec({', '.join(arguments)})"
        left = self._compile_expr(expr.left)
        right = self._compile_expr(expr.right)
        if expr.operator == "in":
            member = expr._resolved_builtin_name
            runtime = "undefined" if member is None else self._builtin_reference(member)
            return f"_geno_in({left}, {right}, {runtime})"
        both_int = self._is_int_expr(expr.left) and self._is_int_expr(expr.right)
        both_numeric = self._is_numeric_expr(expr.left) and self._is_numeric_expr(
            expr.right
        )

        if expr.operator == "/":
            if both_int:
                return f"_safe_div({left}, {right})"
            if both_numeric:
                return f"_float_div({left}, {right})"
            return f"_safe_div({left}, {right})"
        if expr.operator == "+":
            if both_numeric and not both_int:
                return f"({left} + {right})"
            return f"_safe_add({left}, {right})"
        if expr.operator == "*":
            if both_numeric and not both_int:
                return f"({left} * {right})"
            return f"_safe_mul({left}, {right})"
        if expr.operator == "%":
            if both_int:
                return f"_safe_mod({left}, {right})"
            if self._is_numeric_expr(expr.left) and self._is_numeric_expr(expr.right):
                if is_simple_fast_path_expr(expr.left) and is_simple_fast_path_expr(
                    expr.right
                ):
                    if (
                        isinstance(expr.right, (FloatLiteral, IntegerLiteral))
                        and expr.right.value != 0
                    ):
                        return f"({left} % {right})"
                    return f"(({right} !== 0) ? ({left} % {right}) : _divZero())"
                lhs = self._fresh_temp()
                rhs = self._fresh_temp()
                return (
                    f"(({lhs}, {rhs}) => "
                    f"(({rhs} !== 0) ? ({lhs} % {rhs}) : _divZero()))"
                    f"({left}, {right})"
                )
            return f"_safe_mod({left}, {right})"
        if expr.operator in ("==", "!="):
            negation = "!" if expr.operator == "!=" else ""
            nan_free = is_nan_free_structure(expr.left, self._copy_elision_plan)
            flag = ", true" if nan_free else ""
            return f"{negation}_valuesEqual({left}, {right}{flag})"

        # Bitwise and exponentiation use safe wrappers
        if expr.operator == "**":
            if both_numeric and not both_int:
                return f"_float_power({left}, {right})"
            return f"_safe_power({left}, {right})"
        if expr.operator == "<<":
            return f"_safe_lshift({left}, {right})"
        if expr.operator == ">>":
            return f"_safe_rshift({left}, {right})"
        if expr.operator == "&":
            return f"_safe_bitand({left}, {right})"
        if expr.operator == "^":
            return f"_safe_bitxor({left}, {right})"
        if (
            expr.operator == "-"
            and self._is_int_expr(expr.left)
            and self._is_int_expr(expr.right)
        ):
            return f"_safe_sub({left}, {right})"
        if expr.operator in ("<", ">", "<=", ">="):
            cmp = f"_compareOrderedValues({left}, {right})"
            cmp_op = {
                "<": "<",
                ">": ">",
                "<=": "<=",
                ">=": ">=",
            }[expr.operator]
            threshold = "0"
            return f"({cmp} {cmp_op} {threshold})"

        op_map = {
            "-": "-",
            "and": "&&",
            "or": "||",
        }
        js_op = op_map.get(expr.operator, expr.operator)
        return f"({left} {js_op} {right})"

    def _compile_unary_op(self, expr: UnaryOp) -> str:
        operand = self._compile_expr(expr.operand)
        if expr.operator == "-":
            if self._is_int_expr(expr.operand):
                return f"_safe_neg({operand})"
            return f"(-{operand})"
        if expr.operator == "not":
            return f"(!{operand})"
        if expr.operator == "~":
            if self._is_int_expr(expr.operand):
                return f"_safe_bitnot({operand})"
            return f"(~{operand})"
        return operand

    def _compile_typed_json_call(self, expr: FunctionCall) -> str:
        """`json_decode`, `json_encode` or `json_encode_pretty` with its codec.

        The codec is passed as array literals (proposal 0021). Arguments are
        evaluated in source order and passed in parameter order.
        """
        codec = expr._json_codec
        ordered = self._typed_json_arguments(expr)
        shape = _json.dumps(codec.shape, ensure_ascii=False)
        types = _json.dumps(list(codec.types.items()), ensure_ascii=False)
        name = self._compile_expr(expr.function)
        self._trace_candidate(self._trace_callee(name), expr.location)
        if all(a is b for a, b in zip(ordered, expr.arguments)):
            values = ", ".join(self._compile_expr(a.value) for a in ordered)
            return f"{name}({values}, {shape}, {types})"
        temporaries = {id(a): self._fresh_temp() for a in expr.arguments}
        parameters = ", ".join(temporaries[id(a)] for a in expr.arguments)
        sources = ", ".join(self._compile_expr(a.value) for a in expr.arguments)
        values = ", ".join(temporaries[id(a)] for a in ordered)
        return f"(({parameters}) => {name}({values}, {shape}, {types}))({sources})"

    _call_snapshot_helper = "_genoUnsharedPart"
    _deep_copy_helper = "_deepCopy"

    def _compile_function_call(self, expr: FunctionCall) -> str:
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

        reordered_call = self._compile_reordered_call(expr, ordered_args, "undefined")
        if reordered_call is not None:
            names, values, call = reordered_call
            self._trace_candidate(self._trace_callee(values[0]), expr.location)
            self._trace_indirect_call(expr.function, expr.location)
            parameters = ", ".join(names)
            arguments = ", ".join(values)
            return f"(({parameters}) => {call})({arguments})"

        concrete_args = [arg for arg in ordered_args if arg is not None]
        if len(concrete_args) == len(ordered_args):
            fast_path = self._compile_builtin_fast_path(expr, concrete_args)
            if fast_path is not None:
                self._trace_helper(fast_path, expr.location)
                return fast_path

        func = self._compile_expr(expr.function)
        args = ", ".join(
            "undefined" if arg is None else self._compile_call_argument(arg.value)
            for arg in ordered_args
        )
        self._trace_candidate(self._trace_callee(func), expr.location)
        self._trace_indirect_call(expr.function, expr.location)

        return f"{func}({args}{self._err_formatter_argument(expr.function)})"

    def _compile_builtin_fast_path(
        self, expr: FunctionCall, call_args: list[CallArg]
    ) -> str | None:
        """Inline hot builtin calls when types are statically known."""
        builtin_name = getattr(expr, "_resolved_builtin_name", None)
        if builtin_name is None:
            return None

        if builtin_name == "to_string" and len(call_args) == 1:
            formatted = self._compile_formatted_expr(
                call_args[0].value, mode="stringify"
            )
            return f"_checkCollectionSize({formatted})"

        if builtin_name == "json_to_string" and len(call_args) == 1:
            value_expr = call_args[0].value
            shape = self._compile_fstring_shape(value_expr._resolved_type)
            if shape != "null":
                func = self._builtin_reference("json_to_string")
                return f"{func}({self._compile_expr(value_expr)}, {shape})"

        if builtin_name == "print" and len(call_args) == 1:
            formatted = self._compile_formatted_expr(call_args[0].value, mode="display")
            return f"{self._builtin_reference('print')}({formatted})"

        if builtin_name == "divide" and len(call_args) == 2:
            left_expr = call_args[0].value
            right_expr = call_args[1].value
            left = self._compile_expr(left_expr)
            right = self._compile_expr(right_expr)
            if self._is_numeric_expr(left_expr) and self._is_numeric_expr(right_expr):
                if self._is_int_expr(left_expr) and self._is_int_expr(right_expr):
                    return f"_safe_div({left}, {right})"
                return f"_float_div({left}, {right})"

        if (
            builtin_name in {"map", "list_map"}
            and len(call_args) == 2
            and isinstance(call_args[1].value, Identifier)
            and call_args[1].value._resolved_builtin_name == "to_string"
        ):
            list_type = getattr(call_args[0].value, "_resolved_type", None)
            if isinstance(list_type, ListType):
                value = self._compile_expr(call_args[0].value)
                item_var = self._fresh_temp()
                formatted = self._compile_formatted_value(
                    item_var,
                    list_type.element_type,
                    mode="stringify",
                    top_level=True,
                )
                formatted = f"_checkCollectionSize({formatted})"
                return (
                    f"_checkCollectionSize(({value}).map(({item_var}) => {formatted}))"
                )

        if (
            builtin_name == "list_group_by"
            and len(call_args) == 2
            and isinstance(call_args[1].value, Identifier)
            and call_args[1].value._resolved_builtin_name == "to_string"
        ):
            list_type = getattr(call_args[0].value, "_resolved_type", None)
            if isinstance(list_type, ListType):
                value = self._compile_expr(call_args[0].value)
                items_var = self._fresh_temp()
                groups_var = self._fresh_temp()
                item_var = self._fresh_temp()
                key_var = self._fresh_temp()
                group_var = self._fresh_temp()
                bucket_var = self._fresh_temp()
                formatted_key = self._compile_formatted_value(
                    item_var,
                    list_type.element_type,
                    mode="stringify",
                    top_level=True,
                )
                formatted_key = f"_checkCollectionSize({formatted_key})"
                return (
                    f"(({items_var}) => {{ "
                    f"const {groups_var} = []; "
                    f"for (const {item_var} of {items_var}) {{ "
                    f"const {key_var} = {formatted_key}; "
                    f"let {bucket_var} = null; "
                    f"for (const {group_var} of {groups_var}) {{ "
                    f"if (_valuesEqual({group_var}[0], {key_var})) {{ "
                    f"{bucket_var} = {group_var}; break; "
                    "} "
                    "} "
                    f"if ({bucket_var} === null) {{ "
                    f"{groups_var}.push([{key_var}, [{item_var}]]); "
                    "} else { "
                    f"{bucket_var}[1].push({item_var}); "
                    "} "
                    "} "
                    f"return _checkCollectionSize({groups_var}); "
                    f"}})({value})"
                )

        if (
            builtin_name == "option_map"
            and len(call_args) == 2
            and isinstance(call_args[1].value, Identifier)
            and call_args[1].value._resolved_builtin_name == "to_string"
        ):
            option_type = getattr(call_args[0].value, "_resolved_type", None)
            if isinstance(option_type, OptionType):
                value = self._compile_expr(call_args[0].value)
                option_var = self._fresh_temp()
                formatted = self._compile_formatted_value(
                    f"{option_var}.value",
                    option_type.value_type,
                    mode="stringify",
                    top_level=True,
                )
                formatted = f"_checkCollectionSize({formatted})"
                return (
                    f"(({option_var}) => "
                    f"({option_var}._tag === 'Some' ? "
                    f"Some({formatted}) : None_))({value})"
                )

        if (
            builtin_name in {"result_map", "result_map_err"}
            and len(call_args) == 2
            and isinstance(call_args[1].value, Identifier)
            and call_args[1].value._resolved_builtin_name == "to_string"
        ):
            result_type = getattr(call_args[0].value, "_resolved_type", None)
            if isinstance(result_type, ResultType):
                value = self._compile_expr(call_args[0].value)
                result_var = self._fresh_temp()
                if builtin_name == "result_map":
                    active_tag = "Ok"
                    active_field = "value"
                    mapped_type = result_type.ok_type
                    constructor = "Ok"
                else:
                    active_tag = "Err"
                    active_field = "error"
                    mapped_type = result_type.err_type
                    constructor = "Err"
                formatted = self._compile_formatted_value(
                    f"{result_var}.{active_field}",
                    mapped_type,
                    mode="stringify",
                    top_level=True,
                )
                formatted = f"_checkCollectionSize({formatted})"
                return (
                    f"(({result_var}) => "
                    f"({result_var}._tag === '{active_tag}' ? "
                    f"{constructor}({formatted}) : {result_var}))({value})"
                )

        if (
            builtin_name == "map_map_values"
            and len(call_args) == 2
            and isinstance(call_args[1].value, Identifier)
            and call_args[1].value._resolved_builtin_name == "to_string"
        ):
            map_type = getattr(call_args[0].value, "_resolved_type", None)
            if isinstance(map_type, MapType):
                value = self._compile_expr(call_args[0].value)
                map_var = self._fresh_temp()
                result_var = self._fresh_temp()
                key_var = self._fresh_temp()
                value_var = self._fresh_temp()
                formatted = self._compile_formatted_value(
                    value_var,
                    map_type.value_type,
                    mode="stringify",
                    top_level=True,
                )
                formatted = f"_checkCollectionSize({formatted})"
                return (
                    f"(({map_var}) => {{ "
                    f"const {result_var} = new _GENO_MAP(); "
                    f"for (const [{key_var}, {value_var}] of {map_var}) "
                    f"_mapSet({result_var}, {key_var}, {formatted}); "
                    f"return {result_var}; "
                    f"}})({value})"
                )

        if builtin_name == LENGTH_FAST_PATH_BUILTIN and len(call_args) == 1:
            value_expr = call_args[0].value
            if has_len_fast_path(value_expr):
                value = self._compile_expr(value_expr)
                if is_string_type(value_expr):
                    return f"_checkIntegerBits(_stringLength({value}))"
                return f"_checkIntegerBits(({value}).length)"

        if builtin_name == STRING_CHAR_AT_FAST_PATH_BUILTIN and len(call_args) == 2:
            text_expr = call_args[0].value
            index_expr = call_args[1].value
            if is_string_type(text_expr) and self._is_int_expr(index_expr):
                text = self._compile_expr(text_expr)
                index = self._compile_expr(index_expr)
                return f"_stringCharAt({text}, {index})"

        if builtin_name in SUBSTRING_FAST_PATH_BUILTINS and len(call_args) == 3:
            text_expr = call_args[0].value
            start_expr = call_args[1].value
            stop_expr = call_args[2].value
            if (
                is_string_type(text_expr)
                and self._is_int_expr(start_expr)
                and self._is_int_expr(stop_expr)
            ):
                text = self._compile_expr(text_expr)
                start = self._compile_expr(start_expr)
                stop = self._compile_expr(stop_expr)
                return f"_stringSubstring({text}, {start}, {stop})"

        if builtin_name in STRING_AFFIX_FAST_PATH_BUILTINS and len(call_args) == 2:
            text_expr = call_args[0].value
            affix_expr = call_args[1].value
            if is_string_type(text_expr) and is_string_type(affix_expr):
                text = self._compile_expr(text_expr)
                affix = self._compile_expr(affix_expr)
                method = "startsWith" if builtin_name == "starts_with" else "endsWith"
                if is_simple_fast_path_expr(text_expr) and is_simple_fast_path_expr(
                    affix_expr
                ):
                    return f"{text}.{method}({affix})"
                text_temp = self._fresh_temp()
                affix_temp = self._fresh_temp()
                return (
                    f"(({text_temp}, {affix_temp}) => "
                    f"{text_temp}.{method}({affix_temp}))"
                    f"({text}, {affix})"
                )

        if builtin_name == APPEND_FAST_PATH_BUILTIN and len(call_args) == 2:
            list_expr = call_args[0].value
            item_expr = call_args[1].value
            if is_list_type(list_expr):
                list_value = self._compile_expr(list_expr)
                item_value = self._compile_call_argument(item_expr)
                if is_simple_fast_path_expr(list_expr) and is_simple_fast_path_expr(
                    item_expr
                ):
                    return (
                        f"((({list_value}.length + 1) <= _MAX_COLLECTION_SIZE) "
                        f"? [...{list_value}, {item_value}] "
                        f': (() => {{ throw new Error("List size exceeds limit (" + '
                        f'({list_value}.length + 1) + " > " + _MAX_COLLECTION_SIZE + ")"); }})())'
                    )
                list_temp = self._fresh_temp()
                item_temp = self._fresh_temp()
                return (
                    f"(({list_temp}, {item_temp}) => "
                    f"((({list_temp}.length + 1) <= _MAX_COLLECTION_SIZE) "
                    f"? [...{list_temp}, {item_temp}] "
                    f': (() => {{ throw new Error("List size exceeds limit (" + '
                    f'({list_temp}.length + 1) + " > " + _MAX_COLLECTION_SIZE + ")"); }})()))'
                    f"({list_value}, {item_value})"
                )

        return None

    def _reorder_args(
        self, call_args: list[CallArg], param_names: list[str]
    ) -> list[CallArg]:
        result: list[CallArg | None] = [None] * len(param_names)
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            if arg.name is not None:
                if arg.name in param_names:
                    pos = param_names.index(arg.name)
                    result[pos] = arg
                    used_positions.add(pos)
                else:
                    raise ValueError(f"Unknown parameter name: {arg.name}")
            else:
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index < len(param_names):
                    result[positional_index] = arg
                    used_positions.add(positional_index)
                    positional_index += 1

        return [arg for arg in result if arg is not None]

    def _compile_pipeline(self, expr: Pipeline) -> str:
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
            func = self._compile_expr(stage.function)
            argument = self._snapshot_call_value(current_temp, current_expr)
            args = []
            placeholder_found = False

            for arg_expr in stage.arguments:
                if isinstance(arg_expr, PlaceholderExpr):
                    args.append(argument)
                    placeholder_found = True
                else:
                    args.append(self._compile_call_argument(arg_expr))

            if not placeholder_found:
                args = [argument] + args

            arg_str = ", ".join(args)
            self._trace_candidate(
                self._trace_callee(func), stage.location or expr.location
            )
            self._trace_indirect_call(stage.function, stage.location or expr.location)
            arg_str += self._err_formatter_argument(stage.function)
            current = self._bind_match_value(
                current_temp,
                current,
                f"{func}({arg_str})",
                _awaits_directly([stage.function, *stage.arguments]),
            )

            current_expr = None

        return current

    def _compile_lambda(self, expr: LambdaExpr) -> str:
        params = ", ".join(self._mangle_name(p.name) for p in expr.params)

        uses_propagate = self._uses_propagate(expr)
        if expr.block_body is not None or uses_propagate:
            outer_output = self.output
            outer_line = self._out_line
            self.output = StringIO()
            self._mapping_buffer_depth += 1
            try:
                return self._compile_block_lambda(expr, params, uses_propagate)
            finally:
                self._mapping_buffer_depth -= 1
                self.output = outer_output
                # The enclosing statement writes these lines once it embeds
                # the arrow expression; do not count the buffer twice.
                self._out_line = outer_line
        else:
            assert expr.body is not None
            with self._function_scope(p.name for p in expr.params):
                body = self._compile_expr(expr.body)
            return f"(({params}) => {body})"

    def _compile_block_lambda(
        self, expr: LambdaExpr, params: str, uses_propagate: bool
    ) -> str:
        """Return a block arrow expression in its owning lexical scope."""
        initial_indent = self.indent_level
        try:
            self._writeln(f"(({params}) => {{")
            self._indent()
            if uses_propagate:
                self._writeln("try {")
                self._indent()
            with self._function_scope(
                (p.name for p in expr.params), expr.block_body or []
            ):
                if expr.block_body is None:
                    assert expr.body is not None
                    self._writeln(f"return {self._compile_expr(expr.body)};")
                else:
                    for stmt in expr.block_body:
                        self._compile_statement(stmt)
            if uses_propagate:
                self._dedent()
                temporary = self._fresh_temp()
                self._writeln(f"}} catch ({temporary}) {{")
                self._indent()
                self._writeln(
                    f"if ({temporary} instanceof _PropagateReturn) return {temporary}.value;"
                )
                self._writeln(f"throw {temporary};")
                self._dedent()
                self._writeln("}")
            self._dedent()
            self._writeln("})")
            return self.output.getvalue().strip()
        finally:
            self.indent_level = initial_indent

    def _compile_field_default_call(
        self, scope: str, constructor: str, field_name: str
    ) -> str:
        return (
            f"_GENO_FIELD_DEFAULTS.get("
            f"{_json.dumps(scope + '.' + constructor + '.' + field_name)})()"
        )

    def _compile_constructor_call(self, expr: ConstructorCall) -> str:
        if expr.constructor == "None":
            return "None_"
        reordered = self._compile_named_constructor_call(expr)
        if reordered is not None:
            names, values, call = reordered
            if not names:
                return call
            return f"(({', '.join(names)}) => {call})({', '.join(values)})"
        args = ", ".join(self._compile_expr(arg) for arg in expr.arguments)
        return f"{self._mangle_name(expr.constructor)}({args})"

    def _compile_fstring_expr(self, expr: FStringExpr) -> str:
        """Check each interpolation before evaluating the next or joining."""
        builder = self._fresh_temp()
        statements = [f"const {builder} = new _GenoFString();"]
        for part in expr.parts:
            if isinstance(part, str):
                compiled = self._js_string_literal(part)
                statements.append(f"{builder}.append({compiled});")
            else:
                shape = self._compile_fstring_shape(
                    getattr(part, "_resolved_type", None)
                )
                statements.append(
                    f"{builder}.appendValue({self._compile_expr(part)}, {shape});"
                )
        statements.append(f"return {builder}.finish();")
        body = " ".join(statements)
        if _awaits_directly(expr.parts):
            return f"(await (async () => {{ {body} }})())"
        return f"(() => {{ {body} }})()"

    def _compile_fstring_shape(
        self,
        resolved_type: Type | None,
        *,
        active_user_types: frozenset[UserType] = frozenset(),
        definitions: dict[UserType, tuple[str, str]] | None = None,
    ) -> str:
        """Keep static Float/tuple/field information for bounded formatting.

        Recursive user types use the existing constructor formatter callback,
        whose writer branch carries that variant's field information.
        """
        resolved_type = self._static_type(resolved_type)
        if isinstance(resolved_type, AsyncType):
            return '"async"'
        if isinstance(resolved_type, FloatType):
            return '"float"'
        if isinstance(resolved_type, UnitType):
            return '"unit"'

        def nested(value: Type | None) -> str:
            return self._compile_fstring_shape(
                value, active_user_types=active_user_types, definitions=definitions
            )

        if isinstance(resolved_type, (ListType, ArrayType, VecType, SetType)):
            return '["sequence", ' + nested(resolved_type.element_type) + "]"
        if isinstance(resolved_type, (MapType, MutableMapType)):
            return (
                '["map", '
                + nested(resolved_type.key_type)
                + ", "
                + nested(resolved_type.value_type)
                + "]"
            )
        if isinstance(resolved_type, TupleType):
            elements = ", ".join(nested(item) for item in resolved_type.element_types)
            return '["tuple", [' + elements + "]]"
        shared = self._shared_fstring_shapes if definitions is None else None
        if isinstance(resolved_type, UserType):
            if outgrows_instances(resolved_type, active_user_types):
                return "null"
            if definitions is not None:
                if resolved_type in definitions:
                    return definitions[resolved_type][0]
            elif shared is not None:
                shared_key = (self._current_module, resolved_type)
                existing = shared.get(shared_key)
                if existing is not None:
                    return existing[0]
            elif resolved_type in active_user_types:
                return "null"
            active_user_types = active_user_types | {resolved_type}
        if resolved_type is not None:
            variants = self._variant_field_types(resolved_type)
            if variants is not None:
                if isinstance(resolved_type, UserType):
                    if definitions is not None:
                        # Reserve the shape before walking mutually recursive fields.
                        definitions[resolved_type] = (self._fresh_temp(), "")
                    elif shared is not None:
                        shared[(self._current_module, resolved_type)] = (
                            self._fresh_temp(),
                            "",
                        )
                cases = []
                for name, fields in variants.items():
                    field_shapes = ", ".join(
                        "[" + self._js_string_literal(field) + ", " + nested(kind) + "]"
                        for field, kind in fields
                    )
                    cases.append(self._js_string_literal(name) + f": [{field_shapes}]")
                record = '["record", {' + ", ".join(cases) + "}]"
                if isinstance(resolved_type, UserType):
                    if definitions is not None:
                        ref = definitions[resolved_type][0]
                        definitions[resolved_type] = (ref, record)
                        return ref
                    if shared is not None:
                        shared_key = (self._current_module, resolved_type)
                        ref = shared[shared_key][0]
                        shared[shared_key] = (ref, record)
                        return ref
                return record
        return "null"

    def _render_shared_fstring_shapes(self) -> str:
        """Render hoisted UserType display shapes once, freeing the table."""
        shared = self._shared_fstring_shapes
        self._shared_fstring_shapes = None
        if not shared:
            return ""
        declare = " ".join(f"const {ref} = [];" for ref, _ in shared.values())
        link = " ".join(f"{ref}.push(...{record});" for ref, record in shared.values())
        return f"{declare}\n{link}\n"

    def _render_shared_formatters(self) -> str:
        """Render hoisted UserType stringify helpers once, freeing the table."""
        shared = self._shared_formatters
        self._shared_formatters = None
        if not shared:
            return ""
        return "".join(f"{fn_def}\n" for _, fn_def in shared.values())

    def _compile_example_shape(self, result_type: Type | None) -> str:
        """A comparison shape retains Float fields through recursive records."""
        result_type = self._static_type(result_type)
        if isinstance(result_type, AsyncType):  # The driver awaits the call.
            result_type = result_type.result_type
        definitions: dict[UserType, tuple[str, str]] = {}
        shape = self._compile_fstring_shape(result_type, definitions=definitions)
        if not definitions:
            return shape
        # Allocate every record first, then link the fields. The driver
        # walks the shape as far as the actual value goes.
        declare = " ".join(f"const {ref} = [];" for ref, _ in definitions.values())
        link = " ".join(
            f"{ref}.push(...{record});" for ref, record in definitions.values()
        )
        return f"(() => {{ {declare} {link} return {shape}; }})()"

    # ``_compile_with_expr`` lives on ``BaseCompiler``; JS's emission
    # goes through ``_with_expr_emit`` below.  #622 slice.

    def _with_expr_emit(
        self, target: str, updates: list[tuple[str, str]], awaits: bool = False
    ) -> str:
        for field_name, _ in updates:
            _validate_js_record_field_name(
                field_name,
                context="in with expression",
            )
        updates_str = ", ".join(f"{name}: {value}" for name, value in updates)
        if _re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", target):
            return (
                f"_withGenoFormatter(({{...{target}, {updates_str}}}), "
                f"{target}[_GENO_FORMATTER])"
            )
        temp = self._fresh_temp()
        updated = (
            f"_withGenoFormatter({{...{temp}, {updates_str}}}, {temp}[_GENO_FORMATTER])"
        )
        return self._bind_match_value(temp, target, updated, awaits)

    def _compile_match_expr(self, expr: MatchExpr) -> str:
        scrutinee = self._compile_expr(expr.scrutinee)
        match_var = self._fresh_temp()
        awaits_arms = _awaits_directly(expr.arms)

        result_parts = []
        for arm in expr.arms:
            cond, bindings = self._compile_pattern_condition(arm.pattern, match_var)
            if len(arm.body) != 1 or not isinstance(arm.body[0], ReturnStatement):
                raise JSCompileError(
                    "MatchExpr arm body must be exactly one return statement"
                )

            return_stmt = arm.body[0]
            bound_names = self._pattern_bound_names(arm.pattern)
            with self._block_scope(bound_names):
                body_expr = self._compile_expr(return_stmt.value)
            awaits_body = awaits_arms and _awaits_directly(arm.body)
            for var_name, var_expr in reversed(bindings):
                body_expr = self._bind_match_value(
                    var_name, var_expr, body_expr, awaits_body
                )

            if arm.guard is not None:
                with self._block_scope(bound_names):
                    guard_code = self._compile_expr(arm.guard)
                if bindings:
                    guard_with_bindings = guard_code
                    awaits_guard = awaits_arms and _awaits_directly([arm.guard])
                    for var_name, var_expr in reversed(bindings):
                        guard_with_bindings = self._bind_match_value(
                            var_name, var_expr, guard_with_bindings, awaits_guard
                        )
                    cond = f"{cond} && {guard_with_bindings}"
                else:
                    cond = f"{cond} && {guard_code}"

            result_parts.append((cond, body_expr))

        # Fallback must raise at runtime rather than silently returning null.
        # Mirrors the Python backend via _geno_panic — see issue #657.
        result = '_genoPanic("Non-exhaustive match expression")'
        for cond, body in reversed(result_parts):
            result = f"({cond} ? {body} : {result})"

        return self._bind_match_value(match_var, scrutinee, result, awaits_arms)

    @staticmethod
    def _bind_match_value(name: str, value: str, body: str, awaits: bool) -> str:
        if awaits:
            # The result may itself be an Async value. Wrapping it in an
            # array stops the async arrow from implicitly awaiting it.
            return f"((await (async ({name}) => [{body}])({value}))[0])"
        return f"(({name}) => {body})({value})"

    # =========================================================================
    # Helpers
    # =========================================================================

    _JS_ESCAPE_TABLE: dict[int, str] = str.maketrans(
        {
            **{chr(i): f"\\x{i:02x}" for i in range(0x20)},
            "\x7f": "\\x7f",
            "\\": "\\\\",
            '"': '\\"',
            "\n": "\\n",
            "\r": "\\r",
            "\t": "\\t",
            "\0": "\\0",
            "`": "\\`",
            # Keep inline <script> wrappers intact when compiled JS is embedded
            # into single-file HTML output.
            "<": "\\x3C",
        }
    )

    @staticmethod
    def _escape_js_string(s: str) -> str:
        return s.translate(JSCompiler._JS_ESCAPE_TABLE)


# =============================================================================
# Public API
# =============================================================================


def compile_to_js(
    source: str,
    filename: str = "<stdin>",
    typecheck: bool = True,
    source_map: bool = False,
    source_map_file: str | None = None,
    esm: bool = False,
    target_profile: Optional["TargetProfile"] = None,
) -> Union[str, Tuple[str, str]]:
    """Compile Geno source code to JavaScript.

    When *source_map* is True, returns ``(js_code, source_map_json)``
    instead of just ``js_code``.
    When *esm* is True, the output is an ES module with exported functions.
    """
    from .lexer import Lexer
    from .parser import Parser
    from .target_profile import TargetProfile
    from .typechecker import TypeChecker

    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()

    parser = Parser(tokens, source)
    program = parser.parse_program()

    profile = target_profile or TargetProfile.load("node-cli")
    if typecheck:
        checker = TypeChecker(target_profile=profile)
        checker.check_program(program)

    compiler = JSCompiler(track_source_map=source_map)
    include_node_preamble = esm and profile.target != "browser"
    js_code = compiler.compile(
        program,
        esm=include_node_preamble,
        node_host=profile.target != "browser",
    )

    if esm:
        js_code = _to_esm(js_code, program, include_node_preamble=include_node_preamble)

    if source_map:
        out_file = source_map_file or "output.js"
        sm_json = compiler.generate_source_map(
            out_file=out_file,
            sources_content={filename: source},
        )
        if include_node_preamble:
            sm_json = _offset_source_map_lines(sm_json, _ESM_SOURCE_MAP_LINE_DELTA)
        return js_code, sm_json

    return js_code


def _top_level_js_name(name: str, shadows: frozenset[str]) -> str:
    """The name a single-file program's top-level definition compiles to."""
    if name in shadows:
        return f"{name}{HOST_NAME_SUFFIX}"
    return JSCompiler._target_name(name)


def generate_dts(
    program: Program, dependencies: Iterable[tuple[str, Program]] = ()
) -> str:
    """Generate TypeScript declaration file (.d.ts) from a Geno program.

    *dependencies* are the other modules of its project, dependencies first.
    """
    return _TypeScriptDeclarations(program, dependencies).generate()


class _TypeScriptDeclarations:
    """Writes the TypeScript declarations of a program's top-level definitions."""

    _TEMPLATES = {
        "Int": "number",
        "Float": "number",
        "Bool": "boolean",
        "String": "string",
        "Unit": "null",
        "Bytes": "{Uint8Array}",
        "List": "{Array}<{0}>",
        "Map": "{Map}<{0}, {1}>",
        # Instances of the runtime's own classes, not of JavaScript's.
        "Array": "{{ readonly _elements: {Array}<{0}> }}",
        "Vec": "{{ readonly _elements: {Array}<{0}> }}",
        "Set": "{{ readonly _data: {Map}<string, {0}> }}",
        "MutableMap": "{{ readonly _data: {Map}<{0}, {1}> }}",
        "Async": "{Promise}<{0}>",
        "Option": (
            "{{ readonly _tag: 'Some'; readonly value: {0} }}"
            " | {{ readonly _tag: 'None' }}"
        ),
        "Result": (
            "{{ readonly _tag: 'Ok'; readonly value: {0} }}"
            " | {{ readonly _tag: 'Err'; readonly error: {1} }}"
        ),
    }

    # The program's own key among the modules; no module has an empty name.
    _ENTRY = ""

    def __init__(
        self, program: Program, dependencies: Iterable[tuple[str, Program]]
    ) -> None:
        self._program = program
        self._modules = resolve_module_names([*dependencies, (self._ENTRY, program)])
        # The module whose annotations are being written.
        self._module = self._ENTRY
        self._shadows = top_level_runtime_shadows(program)
        own_types = {
            defn.name: defn
            for defn in program.definitions
            if isinstance(defn, (TypeDef, TypeAlias))
        }
        # The types that `export import` adds, by their names in the program.
        self._reexported = {
            name: symbol
            for name, symbol in self._modules[self._ENTRY].type_exports.items()
            if symbol.module != self._ENTRY and name not in own_types
        }
        self._types = own_types.keys() | self._reexported.keys()
        # A Geno type may be named like one of TypeScript's.
        declared = self._types | {
            variant.name
            for defn in [
                *own_types.values(),
                *(symbol.definition for symbol in self._reexported.values()),
            ]
            if isinstance(defn, TypeDef)
            for variant in defn.variants
        }
        self._host = {
            name: f"globalThis.{name}" if name in declared else name
            for name in ("Array", "Map", "Promise", "Uint8Array")
        }
        # Types of other modules that the declarations mention, by the name
        # each is declared under here.
        self._foreign: dict[TypeSymbol, str] = {}
        for name, symbol in self._reexported.items():
            self._foreign.setdefault(symbol, name)
        self._pending: list[TypeSymbol] = []
        self._taken = declared | self._host.keys()

    def generate(self) -> str:
        blocks: list[str] = []
        reexports = {
            name: symbol
            for name, symbol in self._modules[self._ENTRY].exports.items()
            if symbol.module != self._ENTRY
        }
        for defn in self._program.definitions:
            if isinstance(defn, TypeDef):
                blocks.extend(self._type_def(defn))
            elif isinstance(defn, TypeAlias):
                scope = frozenset(defn.type_params)
                blocks.append(
                    f"export type {self._generic(defn.name, defn.type_params)} = "
                    f"{self._value(defn.target_type, scope)};"
                )
            elif isinstance(defn, FunctionDef):
                if defn.name in _HOST_ENTRY_NAMES:
                    reexports.pop(defn.name, None)
                # The module exports a re-export, not a private namesake.
                if defn.name not in reexports:
                    blocks.append(self._function(defn, defn.name))
        blocks.extend(self._reexports(reexports))
        for symbol in self._pending:  # which grows with the types they mention
            blocks.append(self._foreign_type(symbol))
        return "".join(f"{block}\n\n" for block in blocks)

    def _reexports(self, values: Mapping[str, Symbol]) -> Iterator[str]:
        """Declare the types and *values* that `export import` adds."""
        with_type: set[str] = set()
        for name, type_symbol in self._reexported.items():
            defn = type_symbol.definition
            self._module = type_symbol.module
            first_name = self._foreign[type_symbol]
            if first_name != name:
                yield (
                    f"export type {self._generic(name, defn.type_params)} = "
                    f"{self._generic(first_name, defn.type_params)};"
                )
            elif isinstance(defn, TypeDef) and defn.name == name:
                yield from self._type_def(defn)
                with_type.update(variant.name for variant in defn.variants)
            else:
                yield self._foreign_type(type_symbol)
        for name, symbol in values.items():
            self._module = symbol.module
            if isinstance(symbol.definition, FunctionDef):
                yield self._function(symbol.definition, name)
            elif name not in with_type:
                yield self._constructor(symbol, name)

    def _constructor(self, symbol: Symbol, name: str) -> str:
        """Declare a constructor that is exported apart from its type."""
        variant = cast(TypeVariant, symbol.definition)
        used = _type_names([annotation for _, annotation in variant.fields])
        type_params = [
            param
            for type_symbol in self._modules[symbol.module].types.values()
            if isinstance(type_symbol.definition, TypeDef)
            and any(variant is other for other in type_symbol.definition.variants)
            for param in type_symbol.definition.type_params
            if param in used
        ]
        scope = frozenset(type_params)
        js_name = _top_level_js_name(name, self._shadows)
        return (
            f"export declare function {self._generic(js_name, type_params)}"
            f"({self._fields(variant, scope)}): "
            f"{self._object_type(self._properties(variant, scope))};"
        )

    def _foreign_type(self, symbol: TypeSymbol) -> str:
        """Declare a type of another module, without its constructors."""
        self._module = symbol.module
        defn = symbol.definition
        scope = frozenset(defn.type_params)
        if isinstance(defn, TypeAlias):
            target = self._value(defn.target_type, scope)
        else:
            target = " | ".join(
                self._object_type(self._properties(variant, scope))
                for variant in defn.variants
            )
        name = self._generic(self._foreign[symbol], defn.type_params)
        return f"export type {name} = {target};"

    def _type_name(self, symbol: TypeSymbol) -> str:
        if symbol.module == self._ENTRY:
            return symbol.name
        if symbol not in self._foreign:
            name = symbol.name
            if name in self._taken:
                name = f"{module_display_name(symbol.module)}_{name}"
            while name in self._taken:
                name += "_"
            self._taken.add(name)
            self._foreign[symbol] = name
            self._pending.append(symbol)
        return self._foreign[symbol]

    def _properties(self, variant: TypeVariant, scope: frozenset[str]) -> list[str]:
        return [
            f"readonly _tag: '{variant.name}';",
            *(
                f"readonly {name}: {self._value(annotation, scope)};"
                for name, annotation in variant.fields
            ),
        ]

    def _fields(self, variant: TypeVariant, scope: frozenset[str]) -> str:
        """The parameters of a constructor."""
        return ", ".join(
            f"{JSCompiler._target_name(name)}: {self._value(annotation, scope)}"
            for name, annotation in variant.fields
        )

    @staticmethod
    def _object_type(properties: Iterable[str]) -> str:
        return f"{{ {' '.join(properties)} }}"

    def _type_def(self, defn: TypeDef) -> Iterator[str]:
        members: list[str] = []
        for variant in defn.variants:
            fields = self._fields(variant, frozenset(defn.type_params))
            is_the_type = variant.name == defn.name and len(defn.variants) == 1
            used = _type_names([annotation for _, annotation in variant.fields])
            type_params = [
                name for name in defn.type_params if is_the_type or name in used
            ]
            properties = self._properties(variant, frozenset(defn.type_params))
            if variant.name in self._types and not is_the_type:
                # `type Shape = Shape(r: Float) | Dot`: the name is the type's.
                member = self._object_type(properties)
            else:
                member = self._generic(variant.name, type_params)
                body = "".join(f"  {line}\n" for line in properties)
                yield f"export interface {member} {{\n{body}}}"
            constructor = JSCompiler._target_name(variant.name)
            yield (
                f"export declare function {self._generic(constructor, type_params)}"
                f"({fields}): {member};"
            )
            if not is_the_type:
                members.append(member)
        if members:
            name = self._generic(defn.name, defn.type_params)
            yield f"export type {name} = {' | '.join(members)};"

    def _function(self, defn: FunctionDef, name: str) -> str:
        """Declare a function that the program exports as *name*."""
        scope = frozenset(defn.type_params)
        params = ", ".join(
            f"{JSCompiler._target_name(param.name)}"
            f"{'' if param.default_value is None else '?'}: "
            f"{self._value(param.param_type, scope)}"
            for param in defn.params
        )
        result = self._result(defn.return_type, scope)
        if is_async_execution_form(defn):
            result = f"{self._host['Promise']}<{result}>"
        js_name = _top_level_js_name(name, self._shadows)
        return (
            f"export declare function {self._generic(js_name, defn.type_params)}"
            f"({params}): {result};"
        )

    @staticmethod
    def _generic(name: str, type_args: Sequence[str]) -> str:
        return f"{name}<{', '.join(type_args)}>" if type_args else name

    def _result(self, annotation: Any, scope: frozenset[str]) -> str:
        """A function's result: one that returns Unit may return nothing."""
        if annotation is None or (
            isinstance(annotation, SimpleType) and annotation.name == "Unit"
        ):
            return "void"
        return self._value(annotation, scope)

    def _value(self, annotation: Any, scope: frozenset[str]) -> str:
        """The TypeScript type of a value; *scope* holds the type parameters."""
        if isinstance(annotation, ASTFunctionType):
            params = ", ".join(
                f"arg{index}: {self._value(param, scope)}"
                for index, param in enumerate(annotation.param_types)
            )
            return f"({params}) => {self._result(annotation.return_type, scope)}"
        if not isinstance(annotation, SimpleType):
            return "unknown"
        name = annotation.name
        args = [self._value(arg, scope) for arg in annotation.type_params]
        if name in scope:
            return name
        symbol = self._modules[self._module].types.get(name)
        if symbol is not None:
            return self._generic(self._type_name(symbol), args)
        if name == "Tuple":
            return f"[{', '.join(args)}]"
        if name == "Async" and args:
            args = [self._result(annotation.type_params[0], scope)]
        if name in self._TEMPLATES:
            return self._TEMPLATES[name].format(
                *args, "unknown", "unknown", **self._host
            )
        # A builtin record, which this file does not declare.
        return "unknown"


def _type_names(annotations: Iterable[Any]) -> set[str]:
    """Every type name the annotations mention."""
    names: set[str] = set()
    pending = list(annotations)
    while pending:
        annotation = pending.pop()
        if isinstance(annotation, SimpleType):
            names.add(annotation.name)
            pending.extend(annotation.type_params)
        elif isinstance(annotation, ASTFunctionType):
            pending.extend([*annotation.param_types, annotation.return_type])
    return names


_ESM_NODE_PREAMBLE = (
    'import { createRequire as _GENO_CREATE_REQUIRE } from "node:module";\n'
    "const require = _GENO_CREATE_REQUIRE(import.meta.url);\n"
)
_ESM_SOURCE_MAP_LINE_DELTA = _ESM_NODE_PREAMBLE.count("\n") - 1


def _to_esm(
    js_code: str,
    program: Program,
    *,
    include_node_preamble: bool,
    entry_module: tuple[str, tuple[str, ...]] | None = None,
) -> str:
    """Convert compiled JS to ES module format.

    Appends exports for user definitions. Node ESM replaces "use strict" with
    its compatibility preamble; browser ESM retains the harmless directive so
    existing source-map line positions remain stable.

    A project's definitions live inside its modules' functions, so its entry
    module *program* is exported through *entry_module*, the module's object
    and the names in it (``JSCompiler.entry_module``).
    """
    if include_node_preamble:
        # ESM is implicitly strict; the two-line preamble replaces this line.
        js_code = js_code.replace('"use strict";\n', "", 1)
        js_code = _ESM_NODE_PREAMBLE + js_code

    # Collect exported names
    exports: list[str] = []
    shadows = top_level_runtime_shadows(program)
    if entry_module is not None:
        module_object, names = entry_module
        js_code += "\n"
        for index, name in enumerate(names):
            js_code += f"const _geno_export_{index} = {module_object}[{name!r}];\n"
            exports.append(
                f"_geno_export_{index} as {_top_level_js_name(name, shadows)}"
            )
        if exports:
            js_code += "export { " + ", ".join(exports) + " };\n"
        return js_code

    for defn in program.definitions:
        if isinstance(defn, FunctionDef):
            exports.append(_top_level_js_name(defn.name, shadows))
        elif isinstance(defn, TypeDef):
            for variant in defn.variants:
                exports.append(JSCompiler._target_name(variant.name))

    if exports:
        export_line = "export { " + ", ".join(exports) + " };\n"
        js_code += "\n" + export_line

    return js_code


def _canvas_shell_markup(
    *, title: str, width: int, height: int, body_script: str
) -> str:
    """Return the browser shell HTML wrapping a Geno canvas app.

    Shared by the single-file and directory builds so the two cannot drift.

    The shell is responsive: the canvas keeps the logical ``width``/``height``
    the program draws with, while CSS scales the element down to fit the
    viewport at its original aspect ratio. ``width: min(...)`` constrains both
    axes at once, so the whole playfield stays on screen in a window shorter or
    narrower than the canvas instead of overflowing off the top and bottom.
    The third bound is the canvas's own pixel width, so responsiveness only
    ever scales an oversized canvas down: a small canvas keeps its intrinsic
    size on a large screen rather than being blown up and blurred.
    ``box-sizing: border-box`` keeps the 1px border inside that budget (hence
    the ``+ 2px``, so the drawing surface itself renders 1:1), and the viewport
    meta makes the same scaling apply on mobile. Mouse coordinates stay in
    logical canvas units; the runtime rescales them by the element's rendered
    size.
    """
    safe_title = _html.escape(title)
    safe_width = _coerce_canvas_dimension(width, "width")
    safe_height = _coerce_canvas_dimension(height, "height")
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title>
<style>
html, body {{ margin: 0; height: 100%; }}
body {{ background: #111; display: flex; justify-content: center; align-items: center; }}
canvas {{
  display: block;
  box-sizing: border-box;
  border: 1px solid #333;
  aspect-ratio: {safe_width} / {safe_height};
  width: min(100vw, calc(100vh * {safe_width} / {safe_height}), calc({safe_width}px + 2px));
  height: auto;
}}
</style>
</head>
<body>
<canvas id="geno-canvas" width="{safe_width}" height="{safe_height}"></canvas>
{body_script}
</body>
</html>"""


def _wrap_html(
    js_code: str,
    width: int = 800,
    height: int = 600,
    title: str = "Geno App",
    source_map_json: str | None = None,
) -> str:
    """Wrap compiled JS code in a self-contained HTML shell with Canvas.

    The program runs in a function: a top-level `const top` or
    `function location` in a classic script clashes with the page's own.
    """
    script_prefix = _browser_canvas_prologue() + "(() => {"
    sm_comment = ""
    if source_map_json:
        source_map_json = _offset_source_map_lines(
            source_map_json, script_prefix.count("\n")
        )
        b64 = _base64.b64encode(source_map_json.encode()).decode()
        sm_comment = (
            f"\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,{b64}\n"
        )
    return _canvas_shell_markup(
        title=title,
        width=width,
        height=height,
        body_script=f"<script>{script_prefix}{js_code}}})();\n{sm_comment}</script>",
    )


def compile_to_html(
    source: str,
    filename: str = "<stdin>",
    typecheck: bool = True,
    width: int = 800,
    height: int = 600,
    title: str = "Geno App",
    source_map: bool = False,
) -> str:
    """Compile Geno source code to a self-contained HTML file with Canvas."""
    from .lexer import Lexer
    from .parser import Parser
    from .target_profile import TargetProfile
    from .typechecker import TypeChecker

    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()
    parser = Parser(tokens, source)
    program = parser.parse_program()

    if typecheck:
        checker = TypeChecker(target_profile=TargetProfile.load("browser"))
        checker.check_program(program)

    compiler = JSCompiler(track_source_map=source_map)
    js_code = compiler.compile(program, node_host=False)
    sm_json = None
    if source_map:
        sm_json = compiler.generate_source_map(
            out_file="app.js",
            sources_content={filename: source},
        )
    return _wrap_html(
        js_code,
        width=width,
        height=height,
        title=title,
        source_map_json=sm_json,
    )


def compile_project_to_html(
    dep_graph,
    width: int = 800,
    height: int = 600,
    title: str = "Geno App",
    source_map: bool = False,
) -> str:
    """Compile a multi-module project to a self-contained HTML file."""
    compiler = JSCompiler(track_source_map=source_map)
    js_code = compiler.compile_project(dep_graph, node_host=False)

    # Collect source contents from the dependency graph
    sources_content: dict[str, str] = {}
    if source_map:
        for mod_name in dep_graph.sorted_modules:
            rf = dep_graph.file_map.get(mod_name)
            if rf:
                sources_content[str(rf.path)] = dep_graph.original_sources[mod_name]

    sm_json = None
    if source_map:
        sm_json = compiler.generate_source_map(
            out_file="app.js",
            sources_content=sources_content,
        )
    return _wrap_html(
        js_code,
        width=width,
        height=height,
        title=title,
        source_map_json=sm_json,
    )


__all__ = [
    "JS_RESERVED_PRELUDE_NAMES",
    "JSCompileError",
    "JSCompiler",
    "compile_project_to_html",
    "compile_to_html",
    "compile_to_js",
]
