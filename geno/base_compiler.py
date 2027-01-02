"""
Base Compiler
================

Shared infrastructure for the Python and JavaScript compiler backends.
Contains the output buffer, indentation management, definition state,
and target-independent compilation methods.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import copy as shallow_copy
from dataclasses import dataclass
from io import StringIO
from typing import Any, cast

from ._definition_index import DefinitionIndex, collect_definitions
from ._module_names import ModuleNames, Symbol
from .ast_nodes import (
    AssignStatement,
    BinaryOp,
    CallArg,
    ConstructorCall,
    ConstructorPattern,
    ExampleClause,
    Expression,
    FieldAccess,
    FieldAssignStatement,
    ForStatement,
    FunctionCall,
    FunctionDef,
    Identifier,
    IfStatement,
    ImplDef,
    ImportStatement,
    IndexAccess,
    IndexAssignStatement,
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListPattern,
    MatchArm,
    MatchExpr,
    ModuleConstant,
    Parameter,
    Pattern,
    PatternDestructureStatement,
    PipelineStage,
    Program,
    RestPattern,
    ReturnStatement,
    SimpleType,
    SpecBlock,
    Statement,
    TestBlock,
    TraitDef,
    TraitMethodSig,
    TupleDestructureStatement,
    TupleExpr,
    TuplePattern,
    TypeAlias,
    TypeDef,
    TypeIdentifier,
    TypeVariant,
    VariablePattern,
    VarStatement,
    WhileStatement,
    WildcardPattern,
    WithExpr,
    _public_ast_field_names,
    else_if_chain,
)
from .builtin_registry import all_builtin_names, builtin_param_name_lists
from .copy_elision import CopyElisionPlan
from .entrypoint import _awaits_directly
from .host_names import HOST_NAME_SUFFIX, geno_runtime_names
from .parser_patterns import pattern_bound_names
from .project_graph import module_display_name
from .tokens import SourceLocation
from .types import TupleType, UserType

# Built-in type variants that must be registered for dynamic field lookup.
# These mirror the type definitions in the typechecker but are expressed as
# TypeVariant objects so _get_constructor_field_name can resolve them.
_BUILTIN_LOC = SourceLocation(line=0, column=0, filename="<builtin>")
_DUMMY_TYPE = SimpleType(name="Any", location=_BUILTIN_LOC)


def _builtin_variant(name: str, field_names: list[str]) -> TypeVariant:
    """Create a TypeVariant for a built-in constructor with the given field names."""
    return TypeVariant(
        name=name,
        fields=[(f, _DUMMY_TYPE) for f in field_names],
        location=_BUILTIN_LOC,
    )


_BUILTIN_VARIANTS: list[TypeVariant] = [
    # Option
    _builtin_variant("Some", ["value"]),
    _builtin_variant("None", []),
    # Result
    _builtin_variant("Ok", ["value"]),
    _builtin_variant("Err", ["error"]),
    # JsonValue
    _builtin_variant("JsonString", ["value"]),
    _builtin_variant("JsonInt", ["value"]),
    _builtin_variant("JsonFloat", ["value"]),
    _builtin_variant("JsonBool", ["value"]),
    _builtin_variant("JsonNull", []),
    _builtin_variant("JsonArray", ["items"]),
    _builtin_variant("JsonObject", ["entries"]),
    # HttpResponse
    _builtin_variant("HttpResponse", ["status", "body", "headers"]),
    # HttpRequest
    _builtin_variant("HttpRequest", ["method", "path", "query", "headers", "body"]),
    # ProcessResult
    _builtin_variant("ProcessResult", ["exit_code", "stdout", "stderr"]),
    # FileKind
    _builtin_variant("FileKindFile", []),
    _builtin_variant("FileKindDirectory", []),
    _builtin_variant("FileKindSymlink", []),
    _builtin_variant("FileKindOther", []),
    # FileMetadata
    _builtin_variant("FileMetadata", ["kind", "size", "modified_ms"]),
]


def top_level_runtime_shadows(program: Program) -> frozenset[str]:
    """Geno runtime names a program gives a function, a constant, or the
    dispatcher of the trait methods it implements."""
    names: set[str] = set()
    for defn in program.definitions:
        if isinstance(defn, (FunctionDef, ModuleConstant)):
            names.add(defn.name)
        elif isinstance(defn, ImplDef):
            names.update(method.name for method in defn.methods)
    return geno_runtime_names() & names


# The functions a compiled project's own code calls in the entry module.
_HOST_ENTRY_NAMES = frozenset({"main", "init", "update", "render"})

# The array compiled output registers its examples and test blocks in, when it
# is built for `geno test --backend python|js` (proposal 0024).
TEST_REGISTRY_NAME = "_geno_tests"


class BackendCompileError(Exception):
    """A program one compiler backend cannot represent."""

    def __init__(self, message: str, location: SourceLocation | None = None) -> None:
        self.message = message
        self.location = location
        super().__init__(message if location is None else f"{location}: {message}")


def unrepresentable_field(
    error_type: type[BackendCompileError],
    type_name: str,
    variant: TypeVariant,
    index: int,
    problem: str,
) -> BackendCompileError:
    """The error for a record field a backend refuses, which says how to rename it."""
    name = variant.fields[index][0]
    message = f"Record field '{name}' of type '{type_name}' {problem}. Rename it"
    if name not in variant.field_json_names:
        message += (
            f"; @json(name: \"{name}\") before the new name keeps '{name}' in JSON"
        )
    locations = variant._field_locations
    return error_type(message, locations[index] if locations else variant.location)


@dataclass(frozen=True)
class CompiledTestCase:
    """One example or test block a test-harness build registered.

    ``index`` is its position in the compiled registry. ``function`` is the
    name `geno test` reports: the function's name, ``Target.Trait.method``
    for an impl method, or the test block's name. ``ordinal`` is the
    example's position among the function's examples.
    """

    index: int
    module: str | None
    kind: str  # "example" or "test"
    function: str
    ordinal: int = 0
    line: int | None = None
    location: SourceLocation | None = None
    expects_panic: bool = False
    panic_message: str | None = None
    # Filters also match an impl method as `Target.method` and `method`.
    aliases: tuple[str, ...] = ()


class BaseCompiler(ABC):
    """Abstract base class shared by the Python and JS compiler backends.

    Provides:
    - Output buffer and indentation management (_write, _writeln, _indent, _dedent)
    - Definition state (type_defs, func_param_names, trait/impl support)
    - Target-independent helper methods (_fresh_temp, _get_constructor_field_name)
    - Shared control-flow compilation (_compile_if_statement, etc.)

    Subclasses MUST implement the abstract methods that provide target-specific
    syntax tokens and code generation.
    """

    def __init__(self) -> None:
        self.output = StringIO()
        self.indent_level = 0
        self.temp_counter = 0
        # The function of the entry module that the output calls.
        self.entry_name = "main"

        # Definition state — shared across backends
        self.type_defs: dict[str, TypeDef] = {}
        self.type_aliases: dict[str, TypeAlias] = {}
        self.func_param_names: dict[str, list[str]] = {}
        self.trait_defs: dict[str, TraitDef] = {}
        self.impl_defs: dict[tuple[str, str], ImplDef] = {}
        self.trait_dispatch: dict[str, list[tuple[str, str]]] = {}
        # What the names of a project's modules stand for, by module.
        self._module_names: dict[str, ModuleNames] = {}
        # The parameters of the functions the module being compiled reaches
        # through each module it can qualify.
        self._module_param_names: dict[str, dict[str, list[str]]] = {}
        self._constructor_to_variant: dict[str, TypeVariant] = {}
        self._reserved_temp_names: set[str] = set()
        self._shadowed_runtime_names: frozenset[str] = frozenset()
        self._module_constant_names: set[str] = set()
        # Runtime reports name functions as written (proposal 0018): a
        # function of a non-entry module is `Module.function`, and an impl
        # method `Type.method`. See _function_display_name.
        self._display_module: str | None = None
        self._display_name_override: str | None = None
        # Proposal 0024: when a list, this is a test-harness build. Every
        # example and test block is registered as callable thunks, recorded
        # here in registry order, and `main` is not called. ``None`` is an
        # ordinary build.
        self.test_cases: list[CompiledTestCase] | None = None
        # Proposal 0021: whether the program being compiled calls a typed
        # JSON builtin, in which case each type definition registers its
        # constructors for `json_decode` to build values with.
        self._registers_json_constructors = False
        # What the `_` of each pipeline stage call being compiled stands for,
        # innermost last.
        self._piped_values: list[str] = []
        self._test_module: str | None = None
        self._test_impl: tuple[str, str, str] | None = None
        # The function a trace table is being recorded for, and the names it
        # binds anywhere (computed on first use). See _is_indirect_callee.
        # The code being compiled whose names share one host scope chain, and
        # every name it binds (computed when first asked for).
        self._naming_scope_nodes: Sequence[object] = ()
        self._naming_scope_names: frozenset[str] | None = None
        # Host names to define at the end of the module being compiled, each
        # a second name of a top-level function (see _global_reference).
        self._global_aliases: dict[str, str] = {}
        # Dispatchers of the module being compiled that serve one trait: the
        # host name each (trait, method) is called by, where the method's own
        # name is not free or stands for several traits.
        self._trait_dispatchers: dict[tuple[str, str], str] = {}
        self._module_function_names: Collection[str] = ()
        # The project's table of impls by trait, method and constructor, for
        # a bound of an imported generic function that the caller's type meets.
        self._shared_impl_table: str | None = None
        self._active_module_bindings: dict[str, str] = {}
        self._imported_func_param_names: dict[str, list[str]] = {}
        self._copy_elision_plan: CopyElisionPlan = CopyElisionPlan.conservative()
        # The temporaries that hold the indices of the field write being
        # compiled, by the ID of their ``IndexAccess``.
        self._held_indices: dict[int, str] = {}
        self._in_pure_leaf_function: bool = False
        self._definition_index = DefinitionIndex(
            type_defs=self.type_defs,
            type_aliases=self.type_aliases,
            func_param_names=self.func_param_names,
            trait_defs=self.trait_defs,
            impl_defs=self.impl_defs,
            trait_dispatch=self.trait_dispatch,
            constructor_to_variant=self._constructor_to_variant,
        )

        self.func_param_names.update(builtin_param_name_lists())

        # Register built-in type variants for dynamic field lookup
        for variant in _BUILTIN_VARIANTS:
            self._constructor_to_variant[variant.name] = variant

    # =========================================================================
    # Output helpers
    # =========================================================================

    def _write(self, text: str) -> None:
        """Write text to output buffer."""
        self.output.write(text)

    def _writeln(self, text: str = "") -> None:
        """Write an indented line to the output buffer."""
        if text:
            self._write("    " * self.indent_level + text + "\n")
        else:
            self._write("\n")

    def _indent(self) -> None:
        """Increase indentation level."""
        self.indent_level += 1

    def _dedent(self) -> None:
        """Decrease indentation level."""
        self.indent_level = max(0, self.indent_level - 1)

    def _fresh_temp(self) -> str:
        """Generate a fresh temporary variable name."""
        while True:
            self.temp_counter += 1
            name = f"_temp_{self.temp_counter}"
            if name not in self._reserved_temp_names:
                self._reserved_temp_names.add(name)
                return name

    def _hold_operands(
        self, comparison: BinaryOp
    ) -> tuple[BinaryOp, list[tuple[str, Expression]]]:
        """*comparison* over two fresh temporaries, and the side each stands for."""
        check = shallow_copy(comparison)
        sides = []
        for side in ("left", "right"):
            operand = getattr(comparison, side)
            held = Identifier(operand.location, self._fresh_temp())
            held._resolved_type = operand._resolved_type
            setattr(check, side, held)
            sides.append((held.name, operand))
        return check, sides

    def _reset_definition_state(self) -> None:
        """Clear per-program definition state while preserving shared dict aliases."""
        self.temp_counter = 0
        self.type_defs.clear()
        self.type_aliases.clear()
        self.func_param_names.clear()
        self.func_param_names.update(builtin_param_name_lists())
        self.trait_defs.clear()
        self.impl_defs.clear()
        self.trait_dispatch.clear()
        self._module_names = {}
        self._module_param_names = {}
        self._imported_func_param_names.clear()
        self._copy_elision_plan = CopyElisionPlan.conservative()
        self._held_indices = {}
        self._in_pure_leaf_function = False
        self._constructor_to_variant.clear()
        self._reserved_temp_names.clear()
        self._shadowed_runtime_names = frozenset()
        self._global_aliases = {}
        self._module_function_names = ()
        self._trait_dispatchers = {}
        self._shared_impl_table = None
        for variant in _BUILTIN_VARIANTS:
            self._constructor_to_variant[variant.name] = variant

    def _shadow_runtime_names(
        self, program: Program, imports: Mapping[str, Symbol] | None = None
    ) -> None:
        """Rename the runtime names *program* defines or imports.

        Its own ``max`` must not replace the runtime's (proposal 0011), nor
        hide it from the code that still calls the builtin: an operator, or a
        method call on a type the program's ``max`` does not accept.
        """
        imported = {
            name
            for name, symbol in (imports or {}).items()
            if isinstance(symbol.definition, FunctionDef)
        }
        self._shadowed_runtime_names = top_level_runtime_shadows(program) | (
            geno_runtime_names() & imported
        )

    def _reserve_user_temp_names(self, node: object) -> None:
        """Reserve identifiers that appear in the AST before generating temps."""
        reserved = self._reserved_temp_names
        mangle = self._mangle_name
        get_fields = _public_ast_field_names
        seen: set[int] = set()
        stack: list[Any] = [node]
        skip_types = (int, float, bool, bytes, type(None))

        while stack:
            value = stack.pop()
            vtype = type(value)
            if vtype is str:
                if value not in reserved and value.isidentifier():
                    reserved.add(value)
                    reserved.add(mangle(value))
                continue
            if vtype in skip_types:
                continue
            if vtype is list or vtype is tuple or vtype is set or vtype is frozenset:
                value_id = id(value)
                if value_id not in seen:
                    seen.add(value_id)
                    stack.extend(value)
                continue
            if vtype is dict:
                value_id = id(value)
                if value_id not in seen:
                    seen.add(value_id)
                    stack.extend(value.keys())
                    stack.extend(value.values())
                continue
            field_names = get_fields(vtype)
            if field_names:
                value_id = id(value)
                if value_id not in seen:
                    seen.add(value_id)
                    for fname in field_names:
                        child = getattr(value, fname)
                        if child is not None and type(child) not in (
                            int,
                            float,
                            bool,
                            bytes,
                        ):
                            stack.append(child)

    def _validate_runtime_name_collisions(
        self,
        program: Program,
        global_reserved_names: Collection[str],
        local_reserved_names: Collection[str],
        error_type: type[Exception],
        top_level_dispatchers_share_scope: bool = True,
        direct_reference_reserved_names: Collection[str] | None = None,
    ) -> None:
        """Reject every user binding that can overwrite emitted runtime state."""

        shadowed = self._shadowed_runtime_names

        def reject(name: str | None, kind: str) -> None:
            if name is None or name in shadowed:
                return  # renamed away from the runtime's binding
            if name in global_reserved_names:
                raise error_type(
                    f"'{name}' is a reserved runtime name and cannot be used "
                    f"as a {kind} name"
                )

        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                reject(defn.name, "function")
            elif isinstance(defn, TypeAlias):
                reject(defn.name, "type")
            elif isinstance(defn, TypeDef):
                reject(defn.name, "type")
                for variant in defn.variants:
                    reject(variant.name, "constructor")
            elif isinstance(defn, TraitDef):
                reject(defn.name, "trait")
                # Trait dispatchers are emitted as top-level functions named
                # after the method, so their names are global bindings too.
                for trait_method in defn.methods:
                    reject(trait_method.name, "trait method")
            elif isinstance(defn, ImplDef):
                for impl_method in defn.methods:
                    reject(
                        f"{defn.trait_name}_{impl_method.name}_{defn.target_type}",
                        "implementation helper",
                    )
            elif isinstance(defn, ModuleConstant):
                # A constant is emitted as an immutable binding, so a collision
                # with a prelude name is a redeclaration error rather than the
                # silent shadowing a function declaration gets. The mangled
                # name is what collides, but the source name is what to report.
                if defn.name not in shadowed and (
                    defn.name in global_reserved_names
                    or self._mangle_name(defn.name) in global_reserved_names
                ):
                    raise error_type(
                        f"'{defn.name}' is a reserved runtime name and cannot "
                        f"be used as a module constant name"
                    )
            elif isinstance(defn, ImportStatement) and defn.alias:
                reject(defn.alias, "import alias")

        reference_reserved_names = (
            global_reserved_names
            if direct_reference_reserved_names is None
            else direct_reference_reserved_names
        )
        if top_level_dispatchers_share_scope:
            function_names = {
                defn.name
                for defn in program.definitions
                if isinstance(defn, FunctionDef)
            }
            if collisions := function_names & self.trait_dispatch.keys():
                name = min(collisions)
                raise error_type(f"Function '{name}' conflicts with a trait dispatcher")
            constant_names = {
                defn.name
                for defn in program.definitions
                if isinstance(defn, ModuleConstant)
            }
            if collisions := constant_names & self.trait_dispatch.keys():
                name = min(collisions)
                raise error_type(
                    f"Module constant '{name}' conflicts with a trait dispatcher"
                )

        builtins_set = all_builtin_names()
        get_fields = _public_ast_field_names
        prim_types = (str, bool, int, float, bytes, type(None))
        seen_references: set[int] = set()
        ref_stack: list[Any] = [program.definitions]
        while ref_stack:
            value = ref_stack.pop()
            vtype = type(value)
            if vtype is Identifier:
                ident_name = value.name
                if (
                    ident_name in reference_reserved_names
                    and value._resolved_builtin_name is None
                    and ident_name not in builtins_set
                ):
                    raise error_type(
                        f"'{ident_name}' is a reserved runtime name and cannot "
                        "be referenced directly"
                    )
                continue
            if vtype in prim_types:
                continue
            if vtype is list or vtype is tuple:
                value_id = id(value)
                if value_id not in seen_references:
                    seen_references.add(value_id)
                    ref_stack.extend(reversed(value))
                continue
            if vtype is dict:
                value_id = id(value)
                if value_id not in seen_references:
                    seen_references.add(value_id)
                    ref_stack.extend(reversed(tuple(value.values())))
                    ref_stack.extend(reversed(tuple(value.keys())))
                continue
            field_names = get_fields(vtype)
            if field_names:
                value_id = id(value)
                if value_id not in seen_references:
                    seen_references.add(value_id)
                    for fname in reversed(field_names):
                        child = getattr(value, fname)
                        if child is not None and type(child) not in prim_types:
                            ref_stack.append(child)

        # Only helpers emitted directly inside user scopes need local-name
        # protection. Global prelude functions resolve their dependencies in
        # the module/global scope and do not justify banning ordinary locals.
        self._validate_reserved_local_names(
            program,
            local_reserved_names,
            error_type,
        )

    def _validate_renamed_identifiers(
        self, program: Program, error_type: type[Exception]
    ) -> dict[str, str]:
        """Reject two source names that compile to one target name.

        A name renamed away from a host name (``len`` becomes ``len_g``, see
        host_names.py) must not meet a name the program spells that way.
        Returns the source name of each target name.
        """
        names: set[str] = set()
        named_types = {
            Identifier,
            TypeIdentifier,
            FunctionDef,
            Parameter,
            TypeDef,
            TypeVariant,
            LetStatement,
            VarStatement,
            VariablePattern,
            RestPattern,
            ModuleConstant,
        }
        prim_types = (str, bool, int, float, bytes, type(None))
        get_fields = _public_ast_field_names
        stack: list[Any] = [program.definitions]
        while stack:
            value = stack.pop()
            vtype = type(value)
            if vtype in prim_types:
                continue
            if vtype is list or vtype is tuple:
                stack.extend(value)
                continue
            if vtype is dict:
                stack.extend(value.values())
                continue
            if vtype in named_types:
                vname = value.name
                if vname and not (vtype is Identifier and value._builtin_callee):
                    names.add(vname)
                if (
                    vtype is Identifier
                    or vtype is TypeIdentifier
                    or vtype is VariablePattern
                ):
                    continue
            elif vtype is ForStatement or vtype is ListComprehension:
                names.add(value.variable)
            elif vtype is TupleDestructureStatement:
                names.update(value.names)
            elif vtype is ConstructorCall or vtype is ConstructorPattern:
                names.add(value.constructor)
            field_names = get_fields(vtype)
            if field_names:
                for fname in field_names:
                    child = getattr(value, fname)
                    if child is not None and type(child) not in prim_types:
                        stack.append(child)

        sources: dict[str, str] = {}
        for name in sorted(names):
            emitted = self._mangle_name(name)
            other = sources.setdefault(emitted, name)
            if other != name:
                renamed, spelled = (other, name) if other != emitted else (name, other)
                raise error_type(
                    f"'{renamed}' and '{spelled}' would both compile to "
                    f"'{emitted}'; rename one of them"
                )
        return sources

    def _validate_reserved_local_names(
        self,
        program: Program,
        reserved_names: Collection[str],
        error_type: type[Exception],
        imported_names: Collection[str] = (),
    ) -> None:
        """Protect runtime helpers and constants from emitted-name collisions."""

        constant_names: dict[str, str] = {}

        def check_constant_collision(name: str | None) -> None:
            if name is None:
                return
            emitted_name = self._mangle_name(name)
            constant = constant_names.get(emitted_name)
            if constant is not None and constant != name:
                raise error_type(
                    f"Module constant '{constant}' conflicts with '{name}': "
                    f"both compile to '{emitted_name}'"
                )

        for defn in program.definitions:
            if isinstance(defn, ModuleConstant):
                check_constant_collision(defn.name)
                constant_names[self._mangle_name(defn.name)] = defn.name
        for imported_name in imported_names:
            check_constant_collision(imported_name)

        has_constants = bool(constant_names)

        def check_name(name: str | None, kind: str) -> None:
            # Same-spelled locals may shadow constants. A distinct source
            # name that mangles to the constant would capture its references.
            if name is None:
                return
            if has_constants:
                check_constant_collision(name)
            if name in reserved_names:
                raise error_type(
                    f"'{name}' is a reserved runtime name and cannot be used "
                    f"as a {kind} name"
                )

        def check_params(params: list[Parameter], owner: str) -> None:
            for param in params:
                check_name(param.name, f"{owner} parameter")
                if param.default_value is not None:
                    visit_expr(param.default_value)

        def check_pattern(pattern: Pattern) -> None:
            pat: Any = pattern
            ptype = type(pat)
            if ptype is VariablePattern or ptype is RestPattern:
                check_name(pat.name, "pattern binding")
            elif ptype is ConstructorPattern:
                for subpattern in pat.subpatterns:
                    check_pattern(subpattern)
            elif ptype is ListPattern or ptype is TuplePattern:
                for element in pat.elements:
                    check_pattern(element)

        get_fields = _public_ast_field_names
        prim_types = (str, bool, int, float, bytes, type(None))

        def visit_value(root: object) -> None:
            stack: list[Any] = [root]
            while stack:
                value = stack.pop()
                vtype = type(value)
                if vtype in prim_types:
                    continue
                if vtype is list or vtype is tuple:
                    stack.extend(reversed(value))
                    continue
                if isinstance(value, Expression):
                    if vtype is Identifier or vtype is TypeIdentifier:
                        continue
                    expr_any: Any = value
                    if vtype is LambdaExpr:
                        check_params(expr_any.params, "lambda")
                    elif vtype is ListComprehension:
                        check_name(expr_any.variable, "list comprehension binding")
                    field_names = get_fields(vtype)
                    if field_names:
                        for fname in reversed(field_names):
                            child = getattr(value, fname)
                            if child is not None and type(child) not in prim_types:
                                stack.append(child)
                elif isinstance(value, Statement):
                    stmt_any: Any = value
                    if vtype is LetStatement or vtype is VarStatement:
                        check_name(stmt_any.name, "local binding")
                    elif vtype is TupleDestructureStatement:
                        for name in stmt_any.names:
                            check_name(name, "local binding")
                    elif vtype is PatternDestructureStatement:
                        for name in pattern_bound_names(stmt_any.pattern):
                            check_name(name, "local binding")
                    elif vtype is ForStatement:
                        check_name(stmt_any.variable, "for-loop binding")
                    field_names = get_fields(vtype)
                    if field_names:
                        for fname in reversed(field_names):
                            child = getattr(value, fname)
                            if child is not None and type(child) not in prim_types:
                                stack.append(child)
                elif vtype is MatchArm:
                    check_pattern(value.pattern)
                    guard = value.guard
                    body = value.body
                    if body:
                        stack.extend(reversed(body))
                    if guard is not None:
                        stack.append(guard)
                elif vtype is CallArg:
                    stack.append(value.value)

        def visit_expr(expr: Expression | None) -> None:
            if expr is not None:
                visit_value(expr)

        def visit_statements(statements: list[Statement]) -> None:
            if statements:
                visit_value(statements)

        def visit_function(defn: FunctionDef) -> None:
            check_params(defn.params, "function")
            for requires_clause in defn.specs.requires:
                visit_expr(requires_clause.condition)
            for ensures_clause in defn.specs.ensures:
                visit_expr(ensures_clause.condition)
            for example_clause in defn.specs.examples:
                visit_expr(example_clause.input_expr)
                visit_expr(example_clause.output_expr)
            visit_statements(defn.body)

        def visit_trait_method(method: TraitMethodSig) -> None:
            check_params(method.params, "trait method")

        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                check_constant_collision(defn.name)
                visit_function(defn)
            elif isinstance(defn, ImplDef):
                for impl_method in defn.methods:
                    visit_function(impl_method)
            elif isinstance(defn, TraitDef):
                for trait_method in defn.methods:
                    check_constant_collision(trait_method.name)
                    visit_trait_method(trait_method)

    def _open_module_scope(
        self,
        program: Program,
        names: ModuleNames,
        module_bindings: Mapping[str, str],
        error_type: type[Exception],
    ) -> dict[str, tuple[str, str]]:
        """Start compiling a project module: forget the previous module's names
        and record this one's.

        Returns the unqualified names to import, each with the module it comes
        from and its key in that module's object.
        """
        self._active_module_bindings = {
            local: module_bindings[module]
            for local, module in names.namespaces.items()
            if module in module_bindings
        }
        self._shadow_runtime_names(program, names.imports)
        sources = self._validate_renamed_identifiers(program, error_type)
        # An import can share its target name with another name (`max_g` with a
        # `max` defined here) only if the module never spells one of the two.
        # That one stays unbound.
        imported = {
            name: member
            for name, member in self._members_with_copies(names.imports).items()
            if sources.setdefault(self._mangle_name(name), name) == name
        }
        self._validate_reserved_local_names(
            program,
            self._active_module_bindings.keys(),
            error_type,
            imported_names=imported.keys(),
        )

        self._module_param_names = {
            local: self._function_param_names(self._module_names[module].exports)
            for local, module in names.namespaces.items()
        }
        self._imported_func_param_names = self._function_param_names(names.imports)
        self.type_defs.clear()
        self.type_aliases.clear()
        self.func_param_names.clear()
        self.func_param_names.update(builtin_param_name_lists())
        self.func_param_names.update(self._imported_func_param_names)
        self._constructor_to_variant.clear()
        for variant in _BUILTIN_VARIANTS:
            self._constructor_to_variant[variant.name] = variant
        for name, symbol in names.imports.items():
            if isinstance(symbol.definition, TypeVariant):
                self._constructor_to_variant[name] = symbol.definition
        self._start_module_traits({*names.own, *names.imports})
        collect_definitions(program, into=self._definition_index)
        return imported

    @staticmethod
    def _function_param_names(symbols: Mapping[str, Symbol]) -> dict[str, list[str]]:
        return {
            name: [param.name for param in symbol.definition.params]
            for name, symbol in symbols.items()
            if isinstance(symbol.definition, FunctionDef)
        }

    def _function_copies(self, module: str, name: str) -> list[str]:
        """The names of the extra copies of a function (see _js_generics.py)."""
        return []

    def _members_with_copies(
        self, symbols: Mapping[str, Symbol]
    ) -> dict[str, tuple[str, str]]:
        """Each name's module and key there; a function brings its copies."""
        members: dict[str, tuple[str, str]] = {}
        for name, symbol in symbols.items():
            members[name] = (symbol.module, symbol.name)
            if isinstance(symbol.definition, FunctionDef):
                for copy in self._function_copies(symbol.module, symbol.name):
                    members[copy] = (symbol.module, copy)
        return members

    def _module_members(
        self, module: str, module_bindings: Mapping[str, str], *, is_entry: bool
    ) -> dict[str, str]:
        """The object a compiled module returns: its keys and their values.

        A re-export is read from its defining module, not from this module's
        scope, where the name can be a private definition's. The host also
        reaches the entry module's private definitions (`main`).
        """
        names = self._module_names[module]
        members = {
            key: self._mangle_name(name)
            if source == module
            else self._module_member(module_bindings[source], name)
            for key, (source, name) in self._members_with_copies(names.exports).items()
        }
        if is_entry:
            for name in names.own:
                if (
                    name in _HOST_ENTRY_NAMES
                    or name == self.entry_name
                    or name not in members
                ):
                    members[name] = self._mangle_name(name)
        return members

    @abstractmethod
    def _module_member(self, module_object: str, name: str) -> str:
        """Read the member *name* of a compiled module's object."""

    def _param_names_for_function_call(
        self, expr: FunctionCall, func_name: str | None
    ) -> list[str] | None:
        """Return known parameter names for a function call expression."""
        has_named_args = any(arg.name for arg in expr.arguments)
        if not has_named_args:
            return None

        if func_name is not None:
            if cast(Identifier, expr.function)._builtin_callee:
                return builtin_param_name_lists()[func_name]
            trait_name = cast(Identifier, expr.function)._trait
            if trait_name is not None:
                return self._trait_param_names(trait_name, func_name)
            if (
                func_name in self.trait_dispatch
                and func_name not in self._module_function_names
            ):
                trait_params = self._trait_dispatch_param_names_for_call(
                    func_name, expr.arguments
                )
                if trait_params is not None:
                    return trait_params
            if func_name in self._imported_func_param_names:
                return self._imported_func_param_names[func_name]
            return self.func_param_names.get(func_name)

        if isinstance(expr.function, FieldAccess) and isinstance(
            expr.function.target, (Identifier, TypeIdentifier)
        ):
            module_params = self._module_param_names.get(expr.function.target.name, {})
            return module_params.get(expr.function.field_name)

        return None

    def _pattern_destructure_bindings(
        self, pattern: Pattern, scrutinee: str
    ) -> list[tuple[str, str]]:
        """Extract ``(raw_var_name, access_expr)`` pairs from an irrefutable pattern."""
        return [
            (name, expr)
            for name, expr, _annot in self._pattern_destructure_bindings_with_types(
                pattern, scrutinee
            )
        ]

    @staticmethod
    def _annotation_mentions_names(annot: object, names: set[str]) -> bool:
        """Return whether an AST type annotation references any name in *names*."""
        if not isinstance(annot, SimpleType):
            return False
        if annot.name in names:
            return True
        return any(
            BaseCompiler._annotation_mentions_names(param, names)
            for param in annot.type_params
        )

    def _matching_type_defs_for_constructor(self, ctor: str) -> list[TypeDef]:
        """Return all unique ``TypeDef``s defining a variant named *ctor*."""
        seen: set[int] = set()
        matches: list[TypeDef] = []
        candidates: list[TypeDef] = list(self.type_defs.values())
        for defns in self._copy_elision_plan.type_defs.values():
            candidates.extend(defns)
        for tdef in candidates:
            if id(tdef) in seen:
                continue
            seen.add(id(tdef))
            if any(v.name == ctor for v in tdef.variants):
                matches.append(tdef)
        return matches

    def _resolve_variant_field_hint(
        self, ctor: str, field_annot: object, scrutinee_type: object
    ) -> object:
        """Resolve a constructor field's type hint without leaking raw type params."""
        if field_annot is None:
            return None
        matching_defs = self._matching_type_defs_for_constructor(ctor)
        generic_params: set[str] = set()
        for tdef in matching_defs:
            generic_params.update(tdef.type_params)
        if not generic_params or not self._annotation_mentions_names(
            field_annot, generic_params
        ):
            return field_annot
        if (
            isinstance(field_annot, SimpleType)
            and not field_annot.type_params
            and isinstance(scrutinee_type, UserType)
            and len(matching_defs) == 1
            and len(matching_defs[0].type_params) == len(scrutinee_type.type_args)
            and field_annot.name in matching_defs[0].type_params
        ):
            idx = matching_defs[0].type_params.index(field_annot.name)
            return scrutinee_type.type_args[idx]
        return None

    def _pattern_destructure_bindings_with_types(
        self,
        pattern: Pattern,
        scrutinee: str,
        field_annot: object = None,
    ) -> list[tuple[str, str, object]]:
        """Extract ``(raw_var_name, access_expr, type_hint)`` from an irrefutable pattern."""
        if isinstance(pattern, WildcardPattern):
            return []
        if isinstance(pattern, VariablePattern):
            return [(pattern.name, scrutinee, field_annot)]
        if isinstance(pattern, ConstructorPattern):
            ctor = pattern._resolved_constructor or pattern.constructor
            matching_defs = self._matching_type_defs_for_constructor(ctor)
            matching_variants = [
                v for tdef in matching_defs for v in tdef.variants if v.name == ctor
            ]
            if len(matching_variants) == 1:
                variant_field_map = dict(matching_variants[0].fields)
            elif not matching_variants and ctor in self._constructor_to_variant:
                variant_field_map = dict(self._constructor_to_variant[ctor].fields)
            else:
                variant_field_map = {}
            bindings: list[tuple[str, str, object]] = []
            for i, subpat in enumerate(pattern.subpatterns):
                field_name = (
                    pattern.field_names[i]
                    if pattern.field_names is not None
                    else (
                        pattern._constructor_field_names[i]
                        if i < len(pattern._constructor_field_names)
                        else self._get_constructor_field_name(pattern.constructor, i)
                    )
                )
                sub_annot = self._resolve_variant_field_hint(
                    ctor, variant_field_map.get(field_name), field_annot
                )
                bindings.extend(
                    self._pattern_destructure_bindings_with_types(
                        subpat, f"get_field({scrutinee}, {field_name!r})", sub_annot
                    )
                )
            return bindings
        if isinstance(pattern, TuplePattern):
            elem_hints: tuple[object, ...] = ()
            if isinstance(field_annot, TupleType):
                elem_hints = tuple(field_annot.element_types)
            elif isinstance(field_annot, SimpleType) and field_annot.name == "Tuple":
                elem_hints = tuple(field_annot.type_params)
            bindings = []
            for i, elem_pat in enumerate(pattern.elements):
                hint = elem_hints[i] if i < len(elem_hints) else None
                bindings.extend(
                    self._pattern_destructure_bindings_with_types(
                        elem_pat, f"{scrutinee}[{i}]", hint
                    )
                )
            return bindings
        return []

    @staticmethod
    def _reorder_call_args_for_compile(
        call_args: list[CallArg], param_names: list[str]
    ) -> list[CallArg | None]:
        """Reorder named call arguments and preserve skipped middle defaults."""
        result: list[CallArg | None] = [None] * len(param_names)
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            if arg.name is not None:
                if arg.name not in param_names:
                    raise ValueError(f"Unknown parameter name: {arg.name}")
                pos = param_names.index(arg.name)
                result[pos] = arg
                used_positions.add(pos)
            else:
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index < len(param_names):
                    result[positional_index] = arg
                    used_positions.add(positional_index)
                    positional_index += 1

        while result and result[-1] is None:
            result.pop()
        return result

    @staticmethod
    def _compile_float_literal(value: float) -> str:
        """Render IEEE non-finite values without target-specific global names."""
        if math.isnan(value):
            return "(1e309 - 1e309)"
        if math.isinf(value):
            return "-1e309" if value < 0 else "1e309"
        return str(value)

    def _compile_reordered_call(
        self,
        expr: FunctionCall,
        ordered_args: list[CallArg | None],
        missing_value: str,
    ) -> tuple[list[str], list[str], str] | None:
        """Bind source-order argument values before arranging named parameters.

        The returned expression remains at the original call site, including
        inside short-circuit expressions and comprehensions. Hoisting argument
        evaluation into statements would execute effects too early.
        """
        concrete_args = [arg for arg in ordered_args if arg is not None]
        if len(concrete_args) == len(expr.arguments) and all(
            original is ordered
            for original, ordered in zip(expr.arguments, concrete_args)
        ):
            return None

        function_name = self._fresh_temp()
        argument_names = {id(arg): self._fresh_temp() for arg in expr.arguments}
        names = [function_name, *argument_names.values()]
        values = [self._compile_callee(expr.function)] + [
            self._compile_call_argument(arg.value) for arg in expr.arguments
        ]
        arguments = ", ".join(
            missing_value if arg is None else argument_names[id(arg)]
            for arg in ordered_args
        )
        return names, values, f"{function_name}({arguments})"

    _call_snapshot_helper: str
    _deep_copy_helper: str

    def _compile_callee(self, function: Expression) -> str:
        """Compile the function that a call calls."""
        return self._compile_expr(function)

    def _compile_call_argument(self, value: Expression) -> str:
        """Compile one argument, preserving the value read at the call site."""
        return self._snapshot_call_value(self._compile_expr(value), value)

    def _compile_stage_call(self, call: FunctionCall, piped: str) -> str:
        """Compile the *call* a pipeline stage means; *piped* names its `_`."""
        self._piped_values.append(piped)
        try:
            return self._compile_expr(call)
        finally:
            self._piped_values.pop()

    def _snapshot_call_value(self, value: str, expr: Expression | None) -> str:
        # Field writes already unshare each descendant in the write path.
        # Only the root needs separating here; explicit reference types
        # retain their identity in the runtime helper.
        if isinstance(expr, Identifier) and expr._reads_snapshot:
            return value  # copied where it was read
        if self._needs_deep_copy(expr, mutable_binding=True):
            return f"{self._call_snapshot_helper}({value})"
        return value

    def _compile_variable_read(self, expr: Identifier, name: str) -> str:
        """Read the variable compiled as *name*, copying what it may change."""
        if expr._reads_snapshot:
            return f"{self._call_snapshot_helper}({name})"
        return name

    def _bound_value(
        self,
        value: str,
        expr: Expression,
        type_annot: object = None,
        *,
        owns: bool,
        mutable: bool,
    ) -> str:
        """The value a binding takes from *expr*, compiled as *value*."""
        return self._bound_part(
            value,
            self._needs_deep_copy(expr, type_annot, mutable_binding=mutable),
            owns,
        )

    def _bound_part(self, value: str, needs_deep_copy: bool, owns: bool) -> str:
        """A deep copy of *value*, or its own top level, or *value* itself."""
        if needs_deep_copy:
            return f"{self._deep_copy_helper}({value})"
        return f"{self._call_snapshot_helper}({value})" if owns else value

    def _compile_field_default_call(
        self, scope: str, constructor: str, field_name: str
    ) -> str:
        raise NotImplementedError

    def _compile_named_constructor_call(
        self, expr: ConstructorCall
    ) -> tuple[list[str], list[str], str] | None:
        """Bind source-order values for ``Point(y: a, x: b)`` or defaulted fields.

        Returns ``None`` when the arguments are already positional in exact
        field order with no omitted defaults, so the caller emits a plain call.
        """
        order = expr.argument_order
        if order is None:
            if expr.argument_names is not None:
                raise ValueError(
                    f"Named arguments to constructor {expr.constructor} need type "
                    "checking before compilation"
                )
            return None
        has_defaults = any(index == -1 for index in order)
        if not has_defaults and order == list(range(len(expr.arguments))):
            return None
        names = [self._fresh_temp() for _ in expr.arguments]
        values = [self._compile_stored_value(arg) for arg in expr.arguments]
        resolved_ctor = expr._resolved_constructor or expr.constructor
        field_names = expr._constructor_field_names
        if not field_names:
            variant = self._constructor_to_variant.get(expr.constructor)
            field_names = (
                tuple(fn for fn, _ in variant.fields) if variant is not None else ()
            )
        placed_parts: list[str] = []
        for field_name, index in zip(field_names, order):
            if index == -1:
                placed_parts.append(
                    self._compile_field_default_call(
                        expr._constructor_scope, resolved_ctor, field_name
                    )
                )
            else:
                placed_parts.append(names[index])
        placed = ", ".join(placed_parts)
        return names, values, f"{self._mangle_name(expr.constructor)}({placed})"

    @staticmethod
    def _call_args_match_param_names(call_args: list, param_names: list[str]) -> bool:
        """Return whether call args can be reordered against ``param_names``."""
        used_positions: set[int] = set()
        positional_index = 0

        for arg in call_args:
            arg_name = getattr(arg, "name", None)
            if arg_name is not None:
                if arg_name not in param_names:
                    return False
                pos = param_names.index(arg_name)
                if pos in used_positions:
                    return False
                used_positions.add(pos)
            else:
                while positional_index in used_positions:
                    positional_index += 1
                if positional_index >= len(param_names):
                    return False
                used_positions.add(positional_index)
                positional_index += 1

        return True

    def _trait_dispatch_param_names_for_call(
        self, method_name: str, call_args: list
    ) -> list[str] | None:
        """Return the matching trait-dispatch param order for a named call."""
        seen_traits: set[str] = set()
        for trait_name, _type_name in self.trait_dispatch.get(method_name, []):
            if trait_name in seen_traits:
                continue
            seen_traits.add(trait_name)
            param_names = self._trait_param_names(trait_name, method_name)
            if param_names is not None and self._call_args_match_param_names(
                call_args, param_names
            ):
                return param_names
        return None

    def _trait_param_names(self, trait_name: str, method_name: str) -> list[str] | None:
        """The parameter names of a method in its trait's signature."""
        trait_def = self.trait_defs.get(trait_name)
        for method in trait_def.methods if trait_def is not None else ():
            if method.name == method_name:
                return [param.name for param in method.params]
        return None

    # =========================================================================
    # Target-specific abstract methods
    # =========================================================================

    @abstractmethod
    def _compile_statement(self, stmt: Statement) -> None:
        """Dispatch and compile a single statement."""

    @abstractmethod
    def _compile_expr(self, expr: Expression) -> str:
        """Compile an expression and return the target-language string."""

    @staticmethod
    @abstractmethod
    def _target_name(name: str) -> str:
        """Map a Geno identifier to a valid, unreserved target-language name."""

    def _mangle_name(self, name: str) -> str:
        """Return the target-language name a Geno identifier compiles to."""
        if name in self._shadowed_runtime_names:
            return f"{name}{HOST_NAME_SUFFIX}"
        return self._target_name(name)

    @abstractmethod
    def _emit_source_location(self, location) -> None:
        """Emit a source mapping (comment or source-map record)."""

    # =========================================================================
    # Shared constructor field resolution
    # =========================================================================

    def _get_constructor_field_name(self, constructor: str, index: int) -> str:
        """Get the field name for a constructor at a given index.

        This logic is identical across backends.  Built-in type variants are
        registered in ``_constructor_to_variant`` at init time so they are
        resolved dynamically — no hardcoded field maps needed.
        """
        variant = self._constructor_to_variant.get(constructor)
        if variant is not None and index < len(variant.fields):
            return str(variant.fields[index][0])
        return f"field_{index}"

    # =========================================================================
    # Shared control-flow compilation
    # =========================================================================

    @contextmanager
    def _block_scope(
        self,
        bound_names: Iterable[str] = (),
        statements: Sequence[Statement] = (),
    ) -> Iterator[None]:
        """Open a nested Geno block scope around a control-flow body.

        Geno blocks scope their bindings: a `let` inside an `if` shadows a
        same-named binding outside it rather than overwriting it, as both the
        interpreter and `test_shadowing` require.

        Both backends override this, for opposite reasons.  Python scopes per
        function, so it renames a binding that shadows an enclosing one.
        JavaScript is already block scoped and needs no renaming, but it
        rejects two `const` declarations of one name in a single block, so it
        uses *statements* to look ahead for a name this block re-binds.
        """
        yield

    def _compile_if_statement(self, stmt: IfStatement) -> None:
        """Compile an if statement — shared control-flow logic."""
        cond = self._compile_expr(stmt.condition)
        self._writeln(self._if_open(cond))
        self._compile_if_branches(stmt)
        self._emit_block_close()

    def _compile_if_branches(self, stmt: IfStatement) -> None:
        for link in else_if_chain(stmt):
            if link is not stmt and not self._open_else_if(link):
                return
            self._indent()
            if link.then_body:
                with self._block_scope(statements=link.then_body):
                    for s in link.then_body:
                        self._compile_statement(s)
            else:
                self._emit_empty_block()
            self._dedent()

        if link.else_body:
            self._compile_else_body(link.else_body)

    @abstractmethod
    def _open_else_if(self, stmt: IfStatement) -> bool:
        """Start the branch of an `else if`. ``False`` if the rest of its chain
        had to be compiled inside an `else`, and is done."""

    def _compile_else_body(self, body: list[Statement]) -> None:
        self._writeln(self._else_open())
        self._indent()
        with self._block_scope(statements=body):
            for s in body:
                self._compile_statement(s)
        self._dedent()

    # A match or `if` expression with more branches than this compiles to one
    # flat chain: hosts limit how deep an expression may nest.
    _MAX_NESTED_BRANCHES = 24
    # How that chain is written: what its variable starts as, how it takes a
    # matched value (giving a false value) and is read, "and", "or" and a panic.
    _branch_chain: tuple[str, str, str, str, str, str]

    def _compile_branch_chain(self, expr: MatchExpr) -> str | None:
        """Compile *expr* and the `else if` expressions after it, if they are
        many, to ``(test and [value] or test and [value] or panic)[0]``.

        ``[value]`` is true whatever the value is.
        """
        chain = [expr]
        while chain[-1].from_if or chain[-1].from_if_let:
            last = chain[-1].arms[-1].body[0]
            value = last.value if isinstance(last, ReturnStatement) else None
            if not isinstance(value, MatchExpr) or not (
                value.from_if or value.from_if_let
            ):
                break
            chain.append(value)
        if sum(len(link.arms) for link in chain) <= self._MAX_NESTED_BRANCHES:
            return None
        start, hold, held, both, either, panic = self._branch_chain
        awaits = _awaits_directly([expr.scrutinee, *expr.arms])
        variable = self._fresh_temp()
        branches = []
        for link in chain:
            branches.append(hold.format(variable, self._compile_expr(link.scrutinee)))
            # The last arm of an `if` is its `else`: the next link, if any.
            for arm in link.arms if link is chain[-1] else link.arms[:-1]:
                test, value_code = self._compile_match_arm(
                    arm, held.format(variable), awaits
                )
                branches.append(f"({test}) {both} [{value_code}]")
        branches.append(f'{panic}("Non-exhaustive match expression")')
        chosen = f"({f' {either} '.join(branches)})[0]"
        return self._bind_match_value(variable, start, chosen, awaits)

    @abstractmethod
    def _compile_match_arm(
        self, arm: MatchArm, match_var: str, awaits_arms: bool
    ) -> tuple[str, str]:
        """The test and the value of one arm of a match expression."""

    @staticmethod
    @abstractmethod
    def _bind_match_value(name: str, value: str, body: str, awaits: bool) -> str:
        """Evaluate *body* with *name* bound to *value*."""

    def _compile_while_statement(self, stmt: WhileStatement) -> None:
        """Compile a while loop — shared control-flow logic."""
        cond = self._compile_expr(stmt.condition)
        self._writeln(self._while_open(cond))
        self._indent()
        if stmt.body:
            with self._block_scope(statements=stmt.body):
                for s in stmt.body:
                    self._compile_statement(s)
        else:
            self._emit_empty_block()
        self._dedent()
        self._emit_block_close()

    def _compile_for_statement(self, stmt: ForStatement) -> None:
        """Compile a for loop — shared control-flow logic."""
        iterable = self._compile_expr(stmt.iterable)
        var = self._mangle_name(stmt.variable)
        self._writeln(self._for_open(var, iterable))
        self._indent()
        if stmt.body:
            with self._block_scope([stmt.variable], stmt.body):
                for s in stmt.body:
                    self._compile_statement(s)
        else:
            self._emit_empty_block()
        self._dedent()
        self._emit_block_close()

    def _compile_return_statement(self, stmt: ReturnStatement) -> None:
        """Compile a return statement — shared logic."""
        value = self._compile_expr(stmt.value)
        self._writeln(self._return_stmt(value))

    def _compile_assign_statement(self, stmt: AssignStatement) -> None:
        """Compile ``target = value`` — identical across Python and JS
        except for the trailing per-statement terminator (#622 slice)."""
        value = self._compile_expr(stmt.value)
        self._writeln(
            f"{self._mangle_name(stmt.target)} = {value}{self._statement_terminator()}"
        )

    def _needs_deep_copy(
        self,
        stmt_value: Expression | None,
        type_annot: object = None,
        *,
        mutable_binding: bool = False,
    ) -> bool:
        """Return whether *stmt_value* requires a runtime value snapshot."""
        return self._copy_elision_plan.needs_copy(
            stmt_value,
            type_annot,
            in_pure_leaf=self._in_pure_leaf_function,
            mutable_binding=mutable_binding,
        )

    def _compile_index_assign_statement(self, stmt: IndexAssignStatement) -> None:
        """Compile ``target[index] = value`` via the shared runtime
        safety wrapper.  Both backends expose ``_safe_index_set`` with
        identical semantics — Python in ``_runtime_support.py`` and
        JS in ``_js_runtime_support.js`` — so the call emitted here is
        identical across targets except for the trailing terminator."""
        target = self._compile_expr(stmt.target)
        index = self._compile_stored_value(stmt.index)
        value = self._snapshot_value(self._compile_stored_value(stmt.value), stmt.value)
        self._writeln(
            f"_safe_index_set({target}, {index}, {value}){self._statement_terminator()}"
        )

    def _compile_field_assign_statement(self, stmt: FieldAssignStatement) -> None:
        """Compile ``target.field = value``."""
        raise NotImplementedError

    def _hold_value(self, value: str) -> str:
        """Evaluate *value* now, into a temporary whose name is returned."""
        raise NotImplementedError

    def _compiled_identifier_name(self, name: str) -> str:
        """Resolve the variable *name* in the scope being compiled."""
        raise NotImplementedError

    def _compile_growth(self, stmt: AssignStatement) -> bool:
        """Compile ``xs = xs + more`` in place where only ``xs`` holds its value."""
        growth = self._copy_elision_plan.in_place_growth(stmt)
        if growth is None:
            return False
        # Evaluate each operand exactly once, even when the collection is full.
        added = [
            self._hold_value(self._compile_call_argument(operand))
            for operand in growth.operands
        ]
        name = self._compiled_identifier_name(stmt.target)
        self._write_growth(growth.operation, name, added, stmt.value.location)
        return True

    def _write_growth(
        self,
        operation: str,
        name: str,
        added: list[str],
        location: SourceLocation | None,
    ) -> None:
        """Check the new size of the collection *name*, then add to it."""
        raise NotImplementedError

    def _hold_path_indices(self, stmt: FieldAssignStatement) -> None:
        """Evaluate the path of a write whose value is evaluated first.

        The write replaces each part on its path by a copy and changes that
        copy. A value evaluated in between could keep the copy, as in
        ``t.root.left = Some(t.root)``, and change with it. The path's indices
        still come first, and one that names no element still fails first.
        """
        path: list[IndexAccess] = []
        node = stmt.target
        while isinstance(node, (FieldAccess, IndexAccess)):
            if isinstance(node, IndexAccess):
                path.append(node)
            node = node.target
        for step in reversed(path):
            self._held_indices[id(step)] = self._hold_value(
                self._compile_expr(step.index)
            )
            self._writeln(f"{self._compile_expr(step)}{self._statement_terminator()}")

    def _compile_index(self, expr: IndexAccess) -> str:
        """Compile the index of *expr*, or name it if it was evaluated already."""
        return self._held_indices.get(id(expr)) or self._compile_expr(expr.index)

    def _snapshot_value(self, value: str, expr: Expression | None = None) -> str:
        """Apply the target's value-transfer helper; reference types stay shared."""
        if self._needs_deep_copy(expr, None, mutable_binding=True):
            return f"{self._deep_copy_helper}({value})"
        return value

    def _compile_tuple_destructure(self, stmt: TupleDestructureStatement) -> None:
        """Compile ``let/var (a, b, ...) = value``.

        The shared logic is: compile the RHS, declare each target name,
        and hand off to the target-specific ``_tuple_destructure_stmt``
        hook — which knows whether to emit tuple-unpack (Python) or
        array-destructure (JS), and whether the binding is mutable.
        Before this hoist both backends duplicated the compile/mangle
        boilerplate (#622 slice).
        """
        value = self._compile_expr(stmt.value)
        names = ", ".join(self._declare_block_binding(n) for n in stmt.names)
        self._writeln(self._tuple_destructure_stmt(names, value, stmt.mutable))

    def _declare_block_binding(self, name: str) -> str:
        """Resolve a new binding in the current target-language block."""
        return self._mangle_name(name)

    @staticmethod
    def _direct_binding_names(statements: Sequence[Statement]) -> set[str]:
        """Return declarations owned by this block, excluding nested scopes."""
        names: set[str] = set()
        for stmt in statements:
            if isinstance(stmt, (LetStatement, VarStatement)):
                names.add(stmt.name)
            elif isinstance(stmt, TupleDestructureStatement):
                names.update(stmt.names)
            elif isinstance(stmt, PatternDestructureStatement):
                names.update(pattern_bound_names(stmt.pattern))
        return names

    @staticmethod
    def _uses_propagate(defn: FunctionDef | LambdaExpr) -> bool:
        """Check if a function body contains a ? (propagate) expression."""
        body = (
            defn.block_body
            if isinstance(defn, LambdaExpr) and defn.block_body is not None
            else defn.body
        )
        return BaseCompiler._contains_propagate(body)

    _PROPAGATE_SKIP_FIELDS = frozenset(
        {
            "type_annotation",
            "param_type",
            "return_type",
            "var_type",
            "hole_type",
        }
    )
    _PROPAGATE_FIELD_CACHE: dict[type, tuple[str, ...]] = {}

    @staticmethod
    def _contains_propagate(root: object) -> bool:
        """Whether *root* (a node or a list of them) contains a ``?`` of its own.

        A ``?`` inside a nested lambda belongs to that lambda, so it is not
        counted.
        """
        from .ast_nodes import PropagateExpr

        field_cache = BaseCompiler._PROPAGATE_FIELD_CACHE
        skip_fields = BaseCompiler._PROPAGATE_SKIP_FIELDS
        get_fields = _public_ast_field_names
        prim_types = (str, bool, int, float, bytes, type(None))
        stack: list[Any] = [root]

        while stack:
            node = stack.pop()
            node_type = type(node)
            if node_type in prim_types or isinstance(node, LambdaExpr):
                continue
            if isinstance(node, PropagateExpr):
                return True
            if node_type is list or node_type is tuple:
                stack.extend(node)
                continue

            field_names = field_cache.get(node_type)
            if field_names is None:
                public_names = get_fields(node_type)
                field_names = (
                    tuple(n for n in public_names if n not in skip_fields)
                    if public_names
                    else ()
                )
                field_cache[node_type] = field_names

            for field_name in field_names:
                child = getattr(node, field_name)
                if child is not None and type(child) not in prim_types:
                    stack.append(child)

        return False

    def _pattern_bound_names(self, pattern: Pattern) -> set[str]:
        if isinstance(pattern, VariablePattern):
            return {pattern.name}
        if isinstance(pattern, RestPattern):
            return {pattern.name} if pattern.name is not None else set()
        if isinstance(pattern, ConstructorPattern):
            return set().union(
                *(self._pattern_bound_names(p) for p in pattern.subpatterns)
            )
        if isinstance(pattern, (ListPattern, TuplePattern)):
            return set().union(
                *(self._pattern_bound_names(p) for p in pattern.elements)
            )
        return set()

    # =========================================================================
    # Top-level definition compilation
    # =========================================================================

    def _compile_impl_def(self, defn: ImplDef) -> None:
        """Compile an impl block by emitting each method as a mangled
        top-level function.

        The ``ImplDef`` AST node stores a list of ``FunctionDef``-shaped
        methods; we rewrite each with a mangled ``{trait}_{method}_{target}``
        name and hand off to the target-specific ``_compile_function_def``.
        Both backends agree on the mangling scheme and the shape of the
        rewrite — only the source-map bookkeeping differs (JS records a
        mapping at the impl level for finer precision; Python lets the
        nested function-def compilation emit its own ``# geno:`` comment).
        That asymmetry is hidden behind ``_record_impl_def_location``
        below.  #622 slice 3.
        """
        self._record_impl_def_location(defn)
        for method in defn.methods:
            mangled = f"{defn.trait_name}_{method.name}_{defn.target_type}"
            mangled_def = FunctionDef(
                location=method.location,
                name=mangled,
                params=method.params,
                return_type=method.return_type,
                specs=method.specs,
                body=method.body,
                closing_name=None,
                effects=method.effects,
            )
            if checked := method.__dict__.get("_resolved_return_type"):
                mangled_def.__dict__["_resolved_return_type"] = checked
            self._display_name_override = f"{defn.target_type}.{method.name}"
            self._test_impl = (defn.target_type, defn.trait_name, method.name)
            try:
                self._compile_function_def(mangled_def)
            finally:
                self._display_name_override = None
                self._test_impl = None

    # -- Typed JSON (proposal 0021) -------------------------------------------

    @staticmethod
    def _uses_typed_json(programs: Iterable[Program]) -> bool:
        """Whether any call or extern in *programs* needs constructor registration."""
        get_fields = _public_ast_field_names
        prim_types = (str, bool, int, float, bytes, type(None))
        stack: list[Any] = [program.definitions for program in programs]
        while stack:
            node = stack.pop()
            ntype = type(node)
            if ntype in prim_types:
                continue
            if ntype is list or ntype is tuple:
                stack.extend(node)
            elif ntype is dict:
                stack.extend(node.values())
            elif ntype is FunctionCall:
                if node._json_codec is not None:
                    return True
                stack.append(node.function)
                stack.extend(argument.value for argument in node.arguments)
            elif ntype is PipelineStage and node._call is not None:
                stack.append(node._call)
            elif (
                ntype is FunctionDef
                and node._extern_shapes is not None
                and bool(node._extern_shapes.types)
            ):
                return True
            else:
                field_names = get_fields(ntype)
                if field_names:
                    for fname in field_names:
                        child = getattr(node, fname)
                        if child is not None and type(child) not in prim_types:
                            stack.append(child)
        return False

    @staticmethod
    def _typed_json_parameter_names(expr: FunctionCall) -> list[str]:
        return {
            "json_decode": ["text"],
            "json_encode": ["value"],
            "json_encode_pretty": ["value", "indent"],
        }[expr._resolved_builtin_name or ""]

    @staticmethod
    def _typed_json_arguments(expr: FunctionCall) -> list[CallArg]:
        """A typed-JSON call's arguments in parameter order."""
        ordered = BaseCompiler._reorder_call_args_for_compile(
            expr.arguments, BaseCompiler._typed_json_parameter_names(expr)
        )
        return [argument for argument in ordered if argument is not None]

    # -- Test-harness builds (proposal 0024) ---------------------------------

    @staticmethod
    def _example_arguments(defn: FunctionDef, example: ExampleClause) -> list:
        """The argument expressions an example's input stands for.

        As ``geno.harness.example_call_args`` reads a value: a tuple is the
        way to write several arguments, `()` is no argument for a function
        that needs none, and a function with one parameter takes the input
        whole.
        """
        inputs = example.input_expr
        if isinstance(inputs, TupleExpr):
            required = sum(1 for p in defn.params if p.default_value is None)
            if not inputs.elements and required == 0:
                return []
            if len(defn.params) != 1:
                return list(inputs.elements)
        return [inputs]

    @staticmethod
    def _example_spreads(defn: FunctionDef, example: ExampleClause) -> bool:
        """Whether the input is one expression whose tuple value is the
        argument list (`example inputs() -> 3` for a two-parameter function).

        The interpreter spreads the evaluated value; a compiled case reads
        the same from the expression's type.
        """
        inputs = example.input_expr
        return (
            not isinstance(inputs, TupleExpr)
            and len(defn.params) != 1
            and isinstance(getattr(inputs, "_resolved_type", None), TupleType)
        )

    def _register_examples(self, defn: FunctionDef, function_ref: str) -> None:
        """Register *defn*'s examples in a test-harness build."""
        if self.test_cases is None or not defn.specs.examples:
            return
        if self._test_impl is not None:
            target, trait, method = self._test_impl
            name = f"{target}.{trait}.{method}"
            aliases: tuple[str, ...] = (f"{target}.{method}", method)
        else:
            name, aliases = defn.name, ()
        for ordinal, example in enumerate(defn.specs.examples):
            self.test_cases.append(
                CompiledTestCase(
                    index=len(self.test_cases),
                    module=self._test_module,
                    kind="example",
                    function=name,
                    ordinal=ordinal,
                    line=example.location.line if example.location else None,
                    location=example.location,
                    expects_panic=example.expects_panic,
                    panic_message=example.panic_message,
                    aliases=aliases,
                )
            )
            with self._naming_scope(example):
                self._emit_example_case(defn, example, function_ref)

    def _register_test_block(self, block: TestBlock, ordinal: int) -> None:
        """Compile and register a `test` block in a test-harness build."""
        if self.test_cases is None:
            return
        name = self._fresh_temp()
        body = FunctionDef(
            location=block.location,
            name=name,
            params=[],
            return_type=SimpleType(location=block.location, name="Unit"),
            specs=SpecBlock(),
            body=block.body,
        )
        saved = self._display_name_override
        # A report names the block, not the function it is compiled to.
        self._display_name_override = block.name
        try:
            self._compile_function_def(body)
        finally:
            self._display_name_override = saved
        self.test_cases.append(
            CompiledTestCase(
                index=len(self.test_cases),
                module=self._test_module,
                kind="test",
                function=block.name,
                ordinal=ordinal,
                line=block.location.line if block.location else None,
                location=block.location,
            )
        )
        self._emit_test_block_case(self._mangle_name(name))

    def _emit_example_case(
        self, defn: FunctionDef, example: ExampleClause, function_ref: str
    ) -> None:
        raise NotImplementedError

    def _emit_test_block_case(self, function_ref: str) -> None:
        raise NotImplementedError

    @staticmethod
    def _entry_trace_filename(
        program: Program | None, main_defn: FunctionDef | None
    ) -> str | None:
        """Choose the entry filename for a runtime trace table."""
        if main_defn is not None and main_defn.location is not None:
            return main_defn.location.filename
        if program is None:
            return None
        if program.location is not None and program.location.filename:
            return program.location.filename
        for defn in program.definitions:
            loc = getattr(defn, "location", None)
            if loc is not None and loc.filename:
                return str(loc.filename)
        return None

    def _function_display_name(self, defn: FunctionDef) -> str:
        """The name runtime reports give *defn* (proposal 0018, section 2).

        Matches the interpreter's ``Closure.display_name``: the name as
        written, ``Type.method`` for an impl method, and ``Module.function``
        for a function of a module other than the entry module. Host-name
        mangling is never shown.
        """
        if self._display_name_override is not None:
            return self._display_name_override
        if self._display_module is not None:
            return f"{module_display_name(self._display_module)}.{defn.name}"
        return defn.name

    @contextmanager
    def _naming_scope(self, *nodes: object) -> Iterator[None]:
        """Compile *nodes*: a function, or an expression outside any function."""
        saved = (self._naming_scope_nodes, self._naming_scope_names)
        self._naming_scope_nodes, self._naming_scope_names = nodes, None
        try:
            yield
        finally:
            self._naming_scope_nodes, self._naming_scope_names = saved

    def _bound_names(self) -> frozenset[str]:
        """Every name the code being compiled binds, anywhere in it."""
        names = self._naming_scope_names
        if names is None:
            names = frozenset(self._names_bound_in(self._naming_scope_nodes))
            self._naming_scope_names = names
        return names

    def _global_reference(self, name: str) -> str:
        """The host name that reads top-level function or builtin *name* here.

        A Python function's local hides a global of its name in the whole
        function, and a JavaScript `const` in its whole block, while a Geno
        binding hides one only after its declaration. So code that binds
        *name* anywhere reads the global through a second, module-level name.
        """
        target = self._active_module_bindings.get(name)
        if target is not None:
            return target
        return self._module_level_name(name, self._mangle_name(name))

    def _builtin_reference(self, name: str) -> str:
        """The host name that reads builtin *name* here, also in a program with
        a function of that name (see ``_shadow_runtime_names``)."""
        return self._module_level_name(name, self._target_name(name))

    def _module_level_name(self, name: str, target: str) -> str:
        if name not in self._bound_names():
            return target
        alias = self._global_aliases.get(target)
        if alias is None:
            alias = self._global_aliases[target] = self._fresh_temp()
        return alias

    def _callee_reference(self, callee: Identifier) -> str | None:
        """The host name of a function the typechecker chose, or ``None``."""
        if callee._trait is not None:
            return self._trait_method_reference(callee._trait, callee.name)
        if callee._builtin_callee:
            return self._builtin_reference(callee.name)
        if callee._global_callee:
            return self._global_reference(callee.name)
        return None

    def _trait_method_reference(self, trait_name: str, method_name: str) -> str:
        """The host name of the dispatcher of one trait's method."""
        traits = {trait for trait, _type in self.trait_dispatch.get(method_name, ())}
        if traits == {trait_name} and method_name not in self._module_function_names:
            return self._global_reference(method_name)
        key = (trait_name, method_name)
        if key not in self._trait_dispatchers:
            self._trait_dispatchers[key] = self._fresh_temp()
        return self._trait_dispatchers[key]

    def _start_module_traits(self, function_names: Collection[str]) -> None:
        """Forget another module's traits, which this one cannot see."""
        self.trait_defs.clear()
        self.impl_defs.clear()
        self.trait_dispatch.clear()
        self._trait_dispatchers = {}
        self._module_function_names = function_names

    @staticmethod
    def _needs_impl_table(programs: Iterable[Program]) -> bool:
        """Whether a project has impls that names alone don't tell apart.

        Two of its modules declare a trait of one name, or types that have a
        constructor of one name."""
        definitions = [defn for program in programs for defn in program.definitions]
        traits = [defn.name for defn in definitions if isinstance(defn, TraitDef)]
        constructors = [
            variant.name
            for defn in definitions
            if isinstance(defn, TypeDef)
            for variant in defn.variants
        ]
        return any(isinstance(defn, ImplDef) for defn in definitions) and any(
            len(set(names)) < len(names) for names in (traits, constructors)
        )

    def _emit_global_aliases(self) -> None:
        """Define the second names handed out by ``_global_reference``."""
        for target, alias in self._global_aliases.items():
            self._emit_global_alias(alias, target)
        self._global_aliases = {}

    @abstractmethod
    def _emit_global_alias(self, alias: str, target: str) -> None:
        """Bind the module-level name *alias* to the function *target*."""

    @staticmethod
    def _names_bound_in(nodes: Sequence[object]) -> set[str]:
        """The names *nodes* bind anywhere: every parameter, `let`, `var`,
        destructuring, loop, comprehension and pattern variable and lambda
        parameter in them.

        Scopes are ignored, so this is a superset of the names bound where
        any one call is made.
        """
        names: set[str] = set()
        get_fields = _public_ast_field_names
        prim_types = (str, int, float, bool, bytes, type(None))
        stack: list[Any] = list(nodes)
        while stack:
            node = stack.pop()
            node_type = type(node)
            if node_type in prim_types:
                continue
            if node_type is list or node_type is tuple:
                stack.extend(node)
                continue
            if node_type is Identifier or node_type is TypeIdentifier:
                continue
            if node_type is LetStatement or node_type is VarStatement:
                names.add(node.name)
            elif node_type is TupleDestructureStatement:
                names.update(node.names)
            elif node_type is PatternDestructureStatement:
                names.update(pattern_bound_names(node.pattern))
            elif node_type is ForStatement or node_type is ListComprehension:
                names.add(node.variable)
            elif node_type is VariablePattern or node_type is RestPattern:
                if node.name is not None:
                    names.add(node.name)
            elif node_type is LambdaExpr or node_type is FunctionDef:
                names.update(param.name for param in node.params)
            field_names = get_fields(node_type)
            if field_names:
                for field_name in field_names:
                    child = getattr(node, field_name)
                    if child is not None and type(child) not in prim_types:
                        stack.append(child)
        return names

    def _is_indirect_callee(self, function: Expression) -> bool:
        """Whether a call's callee is a function value, not a named function.

        A call through a parameter, a local or any other expression reaches
        a Geno function whose host name the call site does not spell, so the
        trace table also records it under ``TRACE_CALL_KEY`` (proposal 0018,
        section 8). A named function, method, builtin, constructor or module
        function is direct. A name the traced function binds (a parameter or
        local that shadows a function or builtin name, such as a callback
        parameter called ``format``) is a function value too; the test
        ignores scopes, so it errs only towards an extra candidate, which
        can cost a column but never names a call that was not made.
        """
        if isinstance(function, TypeIdentifier):
            return False
        if isinstance(function, Identifier):
            name = function.name
            if name not in self.func_param_names and name not in all_builtin_names():
                return True
            return name in self._bound_names()
        # A module function (`Helper.scale`) is direct; anything else is a
        # value.
        return not (
            isinstance(function, FieldAccess)
            and isinstance(function.target, (Identifier, TypeIdentifier))
            and function.target.name in self._module_param_names
        )

    def _record_impl_def_location(self, defn: ImplDef) -> None:
        """Record the impl block's source location.  No-op by default
        — Python does not emit an impl-level source marker since the
        nested function definitions emit their own.  JS overrides to
        drop a source-map entry at the impl level for finer source
        mapping precision."""

    @abstractmethod
    def _compile_function_def(self, defn: FunctionDef) -> None:
        """Compile a single top-level function definition to the
        target-specific output.  Called from the shared
        ``_compile_impl_def`` above; backends' existing concrete
        implementations already exist — this abstract declaration just
        pins the signature ``BaseCompiler`` relies on."""

    # =========================================================================
    # Expression compilation (partial — incremental #622 hoist)
    # =========================================================================

    def _compile_member_target(self, target: Expression) -> str:
        """Compile what stands before the ``.`` of a field access.

        Only there does a capitalized name mean an imported module; anywhere
        else it is a constructor, even one named like its module.
        """
        if isinstance(target, TypeIdentifier):
            module_binding = self._active_module_bindings.get(target.name)
            if module_binding is not None:
                return module_binding
        return self._compile_expr(target)

    def _compile_with_expr(self, expr: WithExpr) -> str:
        """Compile ``target with (field = value, ...)``.

        The outer shape is identical across backends — compile the
        target expression, compile each update's value expression —
        but the final emission differs:

        Python: ``_dataclasses_replace({target}, name=value, ...)``
                (keyword-argument call into a helper that clones the
                frozen dataclass).
        JS:     ``Object.freeze({...{target}, name: value, ...})``
                (object spread + freeze).

        The target-specific formatter lives in
        ``_with_expr_emit`` below.  #622 slice.
        """
        target = self._compile_expr(expr.target)
        updates = [
            (name, self._compile_stored_value(value)) for name, value in expr.updates
        ]
        awaits = _awaits_directly(value for _name, value in expr.updates)
        return self._with_expr_emit(target, updates, awaits)

    def _compile_stored_value(self, value: Expression) -> str:
        """Compile a value that a field or an item takes, or a map's key."""
        return self._compile_expr(value)

    @abstractmethod
    def _with_expr_emit(
        self, target: str, updates: list[tuple[str, str]], awaits: bool = False
    ) -> str:
        """Emit the final ``with`` expression given a pre-compiled
        *target* string and a list of ``(field_name, compiled_value)``
        pairs, some of which await if *awaits*.  See ``_compile_with_expr``
        for the per-backend shape."""

    # =========================================================================
    # Syntax token hooks — override in subclasses
    # =========================================================================

    @abstractmethod
    def _if_open(self, cond: str) -> str:
        """Return the opening line for an if statement.
        Python: 'if {cond}:'   JS: 'if ({cond}) {'
        """

    @abstractmethod
    def _else_open(self) -> str:
        """Return the else line.
        Python: 'else:'   JS: '} else {'
        """

    @abstractmethod
    def _while_open(self, cond: str) -> str:
        """Return the opening line for a while loop.
        Python: 'while {cond}:'   JS: 'while ({cond}) {'
        """

    @abstractmethod
    def _for_open(self, var: str, iterable: str) -> str:
        """Return the opening line for a for loop.
        Python: 'for {var} in {iterable}:'   JS: 'for (const {var} of {iterable}) {'
        """

    @abstractmethod
    def _return_stmt(self, value: str) -> str:
        """Return a return statement string.
        Python: 'return {value}'   JS: 'return {value};'
        """

    @abstractmethod
    def _tuple_destructure_stmt(self, names_csv: str, value: str, mutable: bool) -> str:
        """Return the full line that destructures *value* into *names_csv*.

        Python: ``"({names_csv}) = {value}"`` (tuple unpacking; both
        ``let`` and ``var`` share the same emission — Python has no
        equivalent of the JS ``let``/``const`` distinction at binding
        time).

        JS: ``"{'let' if mutable else 'const'} [{names_csv}] = {value};"``
        (array destructuring; the ``mutable`` flag selects the binding
        keyword).
        """

    @abstractmethod
    def _statement_terminator(self) -> str:
        """Per-statement terminator appended to simple expression
        statements.  Python emits nothing (newlines terminate
        statements); JS emits ``;``.  Used by shared simple-statement
        compilers hoisted into ``BaseCompiler`` (#622).  Future
        incremental slices (augmented assigns, ``break`` / ``continue``,
        etc.) can reuse the same hook without growing the surface."""

    def _emit_empty_block(self) -> None:
        """Emit a placeholder for an empty block (Python: pass, JS: nothing)."""

    def _emit_block_close(self) -> None:
        """Emit block-closing syntax (Python: nothing, JS: '}')."""

    # =========================================================================
    # Trait-dispatcher emission — shared shape, target-specific tokens
    #
    # Both backends previously kept a full, parallel copy of
    # ``_emit_trait_dispatchers``.  The outer scaffolding (iterate
    # ``trait_dispatch`` → for each method iterate impls → chain of
    # ``if`` / ``elif`` dispatching on ``self_arg``'s constructor →
    # trailing error branch) is target-independent, so it lives here.
    # Subclasses provide the four emission hooks below for their
    # specific syntax.  First slice of the #622 BaseCompiler hoist —
    # subsequent iterations can lift more of the overlapping visitor
    # methods using the same pattern.
    # =========================================================================

    def _emit_trait_dispatchers(self) -> None:
        """Emit the module's dispatch wrapper functions for trait methods."""
        if self._shared_impl_table is not None:
            for method_name, impls in self.trait_dispatch.items():
                for trait_name, type_name in impls:
                    for receiver in self._impl_receivers(trait_name, type_name):
                        self._emit_shared_impl(
                            f"{trait_name}.{method_name}.{receiver}",
                            f"{trait_name}_{method_name}_{type_name}",
                        )
        for method_name, impls in self.trait_dispatch.items():
            if method_name not in self._module_function_names:
                self._emit_trait_dispatcher(
                    self._mangle_name(method_name), method_name, impls[0][0], impls
                )
        for (trait_name, method_name), dispatcher in self._trait_dispatchers.items():
            impls = [
                impl
                for impl in self.trait_dispatch.get(method_name, ())
                if impl[0] == trait_name
            ]
            self._emit_trait_dispatcher(dispatcher, method_name, trait_name, impls)

    def _emit_trait_dispatcher(
        self,
        dispatcher: str,
        method_name: str,
        first_trait: str,
        impls: Sequence[tuple[str, str]],
    ) -> None:
        """Emit the function *dispatcher*, which runs the receiver's impl."""
        self._writeln()
        self._open_dispatcher(dispatcher)
        self._indent()
        receiver = self._emit_receiver_name()
        for i, (trait_name, type_name) in enumerate(impls):
            self._emit_dispatcher_arm(
                receiver,
                is_first=(i == 0),
                receivers=self._impl_receivers(trait_name, type_name),
                mangled=f"{trait_name}_{method_name}_{type_name}",
            )
        self._emit_dispatcher_else(
            receiver, first_trait, method_name, has_arms=bool(impls)
        )
        self._close_dispatcher()

    def _impl_receivers(self, trait_name: str, type_name: str) -> tuple[str, ...]:
        """The names a dispatcher knows the values of an impl's type by.

        They are the type's constructors, after its constructor scope if the
        project has a table of impls: another module's type may have
        constructors of the same names."""
        impl = self.impl_defs.get((trait_name, type_name))
        if impl is not None and impl._target_constructors is not None:
            if self._shared_impl_table is not None and impl._target_scope:
                return (impl._target_scope, *impl._target_constructors)
            return impl._target_constructors
        type_def = self.type_defs.get(type_name)
        if type_def is None:
            return (type_name,)
        return tuple(variant.name for variant in type_def.variants)

    @abstractmethod
    def _emit_receiver_name(self) -> str:
        """Return an expression for the name a dispatcher knows its receiver by.

        That is its constructor. With a table of impls it is the constructor
        scope which the table has for the receiver's type, if any: this emits
        a variable for it.
        """

    @abstractmethod
    def _emit_shared_impl(self, key: str, mangled: str) -> None:
        """Enter an impl helper into the project's table of impls."""

    @abstractmethod
    def _open_dispatcher(self, dispatcher: str) -> None:
        """Emit the opening of the function *dispatcher* (a host name).

        Python: ``def {dispatcher}(self_arg, *_args):``
        JS:     ``function {dispatcher}(self_arg, ...args) {``

        Responsible for writing the declaration line; the caller then
        calls ``_indent()`` so subsequent arm emissions are nested.
        """

    @abstractmethod
    def _emit_dispatcher_arm(
        self,
        receiver: str,
        *,
        is_first: bool,
        receivers: tuple[str, ...],
        mangled: str,
    ) -> None:
        """Emit one ``if`` / ``elif`` arm of the dispatcher.

        Python form::

            if/elif {receiver} in (...):
                return {mangled}(self_arg, *_args)

        JS form::

            if/} else if ([...].includes({receiver})) {
                return {mangled}(self_arg, ...args);

        Subclasses manage arm-local block-open / dedent punctuation;
        Python closes each arm with a dedent while JS leaves the brace
        open for the next ``else if`` and relies on
        ``_emit_dispatcher_else`` / ``_close_dispatcher`` to finalise.
        """

    @abstractmethod
    def _emit_dispatcher_else(
        self, receiver: str, first_trait: str, method_name: str, *, has_arms: bool
    ) -> None:
        """Emit the final ``else`` branch, the whole body without *has_arms*.

        It calls the impl another module of the project gives the type, if
        the project has a table of them, and otherwise raises / throws.
        """

    @abstractmethod
    def _close_dispatcher(self) -> None:
        """Close the dispatcher function (emit trailing brace / dedent)."""
