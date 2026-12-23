"""
Symbol table for scope-aware rename and find-references.

Walks the AST and builds a mapping from each identifier usage to its
definition site, enabling semantic (not text-based) symbol resolution.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from .ast_nodes import (
    AssertStatement,
    AssignStatement,
    CallArg,
    ConstructorCall,
    ConstructorPattern,
    Expression,
    ExpressionStatement,
    FieldAccess,
    FieldAssignStatement,
    ForStatement,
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
    LambdaExpr,
    LetStatement,
    ListComprehension,
    ListPattern,
    MapLiteral,
    MatchArm,
    MatchExpr,
    MatchStatement,
    ModuleConstant,
    Parameter,
    Pattern,
    PatternDestructureStatement,
    Pipeline,
    Program,
    RestPattern,
    ReturnStatement,
    SimpleType,
    Statement,
    TestBlock,
    TraitDef,
    TraitMethodSig,
    TupleDestructureStatement,
    TuplePattern,
    TypeAlias,
    TypeAnnotation,
    TypeDef,
    TypeIdentifier,
    TypeVariant,
    VariablePattern,
    VarStatement,
    WhileStatement,
    WithExpr,
)
from .builtin_registry import ALWAYS_AVAILABLE_BUILTINS
from .stdlib_scope import binds_unqualified
from .tokens import SourceLocation

# Kinds whose names a type annotation, a bound or an impl looks up.
_TYPE_KINDS = frozenset({"type", "trait", "type parameter"})


@dataclass(frozen=True)
class SymbolDef:
    """A symbol definition site."""

    name: str
    location: SourceLocation
    # "function", "variable", "parameter", "type", "trait", "constructor",
    # "module", "field", "method" (of a trait) or "type parameter"
    kind: str
    module_name: str | None = None
    # Where the name itself is written, when ``location`` is the start of the
    # construct that declares it.
    name_location: SourceLocation | None = None
    # What `import M (name as alias)` gives this name to.
    alias_of: SymbolDef | None = None

    @property
    def written_at(self) -> SourceLocation:
        """Where the name is written."""
        return self.name_location or self.location

    @property
    def origin(self) -> SymbolDef:
        """The definition an import alias stands for, or this one."""
        defn = self
        while defn.alias_of is not None:
            defn = defn.alias_of
        return defn


@dataclass(frozen=True)
class SymbolRef:
    """A reference to a symbol."""

    name: str
    location: SourceLocation
    definition: SymbolDef
    # The name labels an argument or a field: in `f(x:)` it shares its token
    # with the variable passed.
    label: bool = False


class Scope:
    """A lexical scope that maps names to definitions.

    Values, types and modules are looked up apart, as the checker does:
    `type P = P(x: Int)` declares both a type and a constructor `P`.
    """

    def __init__(self, parent: Scope | None = None):
        self.parent = parent
        self.bindings: dict[str, SymbolDef | None] = {}
        self.types: dict[str, SymbolDef | None] = {}
        self.modules: dict[str, SymbolDef | None] = {}

    def bind(self, name: str, defn: SymbolDef) -> None:
        if defn.kind in _TYPE_KINDS:
            self.types[name] = defn
        elif defn.kind == "module":
            self.modules[name] = defn
        else:
            self.bindings[name] = defn

    def hide(self, name: str) -> None:
        """Make *name* a value this scope defines without a declaration."""
        self.bindings[name] = None

    def lookup(self, name: str) -> SymbolDef | None:
        """The value *name* refers to, or else the module or type."""
        return (
            self._find("bindings", name)
            or self._find("modules", name)
            or self._find("types", name)
        )

    def lookup_type(self, name: str) -> SymbolDef | None:
        return self._find("types", name)

    def lookup_module(self, name: str) -> SymbolDef | None:
        return self._find("modules", name)

    def exported(self) -> list[tuple[str, SymbolDef]]:
        """Each name and definition bound in this scope itself."""
        return [
            (name, defn)
            for space in (self.types, self.bindings)
            for name, defn in space.items()
            if defn is not None
        ]

    def _find(self, space: str, name: str) -> SymbolDef | None:
        scope: Scope | None = self
        while scope is not None:
            names: dict[str, SymbolDef | None] = getattr(scope, space)
            if name in names:
                return names[name]
            scope = scope.parent
        return None

    def child(self) -> Scope:
        return Scope(parent=self)


_Symbol = TypeVar("_Symbol", bound=SymbolDef | SymbolRef)


def _track_edit(operation: Callable[..., Any]) -> Callable[..., Any]:
    """Invalidate before editing, even if an iterable fails partway through."""

    def edit(self: _SymbolList[Any], *args: Any, **kwargs: Any) -> Any:
        self.revision = object()
        return operation(self, *args, **kwargs)

    return edit


class _SymbolList(list[_Symbol]):
    """Give table-owned lists a new identity token on every mutation."""

    def __init__(self, items: Iterable[_Symbol] = ()) -> None:
        super().__init__(items)
        self.revision = object()

    __setitem__ = _track_edit(list.__setitem__)
    __delitem__ = _track_edit(list.__delitem__)
    __iadd__ = _track_edit(list.__iadd__)
    __imul__ = _track_edit(list.__imul__)
    append = _track_edit(list.append)
    clear = _track_edit(list.clear)
    extend = _track_edit(list.extend)
    insert = _track_edit(list.insert)
    pop = _track_edit(list.pop)
    remove = _track_edit(list.remove)
    reverse = _track_edit(list.reverse)
    sort = _track_edit(list.sort)


def _revision(items: list[Any]) -> object:
    # Plain lists supplied by callers can change through outside references.
    # Rebuild on demand for them instead of relying on their length.
    return items.revision if isinstance(items, _SymbolList) else object()


@dataclass
class SymbolTable:
    """Maps identifier locations to their definitions."""

    # All definitions found
    definitions: list[SymbolDef] = field(default_factory=_SymbolList)
    # All references found (each mapped to its definition)
    references: list[SymbolRef] = field(default_factory=_SymbolList)
    # Module namespace bindings (for qualified access like Module.func)
    module_scopes: dict[str, Scope] = field(default_factory=dict)
    # Each `x:` that is both a label and the variable `x` it labels.
    shared_labels: set[SourceLocation] = field(default_factory=set)
    # Pairs of definitions that share a name by construction, so that a rename
    # changes both: a record type and its constructor, for one.
    linked: list[tuple[SymbolDef, SymbolDef]] = field(default_factory=list)
    # Names whose meaning depends on a value's type (fields, methods and the
    # labels of a method call's arguments) and that nothing has resolved.
    unresolved_members: dict[SourceLocation, str] = field(default_factory=dict)
    # References already recorded, so the same use is recorded once.
    _recorded: set[SymbolRef] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    _refs_by_def: dict[SymbolDef, list[SymbolRef]] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _refs_by_line: dict[tuple[str, int], list[SymbolRef]] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _ref_revision: object = field(default=None, init=False, repr=False, compare=False)
    _defs_by_line: dict[tuple[str, int], list[SymbolDef]] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _names_by_line: dict[tuple[str, int], list[SymbolDef]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _def_revision: object = field(default=None, init=False, repr=False, compare=False)

    _recorded_revision: object = field(
        default=None, init=False, repr=False, compare=False
    )

    def _ensure_ref_indexes(self) -> None:
        revision = _revision(self.references)
        if self._ref_revision is revision:
            return
        by_def: dict[SymbolDef, list[SymbolRef]] = {}
        by_line: dict[tuple[str, int], list[SymbolRef]] = {}
        for ref in self.references:
            by_def.setdefault(ref.definition, []).append(ref)
            loc = ref.location
            by_line.setdefault((loc.filename, loc.line), []).append(ref)
        self._refs_by_def = by_def
        self._refs_by_line = by_line
        self._ref_revision = revision

    def _ensure_def_indexes(self) -> dict[tuple[str, int], list[SymbolDef]]:
        revision = _revision(self.definitions)
        if self._defs_by_line is not None and self._def_revision is revision:
            return self._defs_by_line
        by_line: dict[tuple[str, int], list[SymbolDef]] = {}
        names_by_line: dict[tuple[str, int], list[SymbolDef]] = {}
        for defn in self.definitions:
            loc = defn.location
            by_line.setdefault((loc.filename, loc.line), []).append(defn)
            loc = defn.written_at
            names_by_line.setdefault((loc.filename, loc.line), []).append(defn)
        self._defs_by_line = by_line
        self._names_by_line = names_by_line
        self._def_revision = revision
        return by_line

    def add_reference(self, ref: SymbolRef) -> None:
        """Record a reference unless the same use is already recorded.

        The parser reads a compound assignment's target twice
        (``total += x`` is ``total = total + x``), and the read is a copy at
        the same location, so a walk of the AST meets that one use twice.
        Recording it twice would give rename two overlapping edits, which
        the LSP forbids, and list the use twice in references.
        """
        revision = _revision(self.references)
        if self._recorded_revision is not revision:
            self._recorded = set(self.references)
            self._recorded_revision = revision
        if ref in self._recorded:
            return
        self._recorded.add(ref)
        self.references.append(ref)
        self._recorded_revision = _revision(self.references)
        if (
            self._refs_by_def is not None
            and self._refs_by_line is not None
            and self._ref_revision is revision
        ):
            self._refs_by_def.setdefault(ref.definition, []).append(ref)
            loc = ref.location
            self._refs_by_line.setdefault((loc.filename, loc.line), []).append(ref)
            self._ref_revision = self._recorded_revision

    def refs_for_def(self, defn: SymbolDef) -> list[SymbolRef]:
        """Find all references that point to a given definition."""
        self._ensure_ref_indexes()
        assert self._refs_by_def is not None
        return list(self._refs_by_def.get(defn, ()))

    def name_at(self, filename: str, line: int, col: int) -> SymbolDef | None:
        """Find the definition whose own name is written at the given location."""
        self._ensure_def_indexes()
        for d in self._names_by_line.get((filename, line), ()):
            column = d.written_at.column
            if column <= col < column + len(d.name):
                return d
        return None

    def def_at(self, filename: str, line: int, col: int) -> SymbolDef | None:
        """Find the definition at the given location."""
        d = self.name_at(filename, line, col)
        if d:
            return d
        for d in self._ensure_def_indexes().get((filename, line), ()):
            if d.location.column <= col < d.location.column + len(d.name):
                return d
        return None

    def ref_at(self, filename: str, line: int, col: int) -> SymbolRef | None:
        """Find the reference at the given location.

        In `f(x:)`, that is the variable passed rather than the parameter.
        """
        self._ensure_ref_indexes()
        assert self._refs_by_line is not None
        found = None
        for r in self._refs_by_line.get((filename, line), ()):
            if r.location.column <= col < r.location.column + len(r.name):
                if not r.label:
                    return r
                found = found or r
        return found

    def symbol_at(
        self, filename: str, line: int, col: int, name: str | None = None
    ) -> SymbolDef | None:
        """Find the definition that the symbol at (line, col) refers to.

        Works whether the cursor is on a definition or a reference.
        If name is provided, uses it for name-based fallback lookup.
        """
        # Check if cursor is on a definition's name
        d = self.name_at(filename, line, col)
        if d:
            return d
        # Check if cursor is on a reference
        r = self.ref_at(filename, line, col)
        if r:
            return r.definition
        # The start of a declaration stands for what it declares
        d = self.def_at(filename, line, col)
        if d:
            return d
        # Fallback: find definition by name on the same line
        if name:
            for d in self._ensure_def_indexes().get((filename, line), ()):
                if d.name == name:
                    return d
            # Check references by name on same line
            self._ensure_ref_indexes()
            assert self._refs_by_line is not None
            for r in self._refs_by_line.get((filename, line), ()):
                if r.name == name:
                    return r.definition
        return None

    def all_locations(self, defn: SymbolDef) -> list[SourceLocation]:
        """Return definition + all reference locations for a symbol."""
        self._ensure_ref_indexes()
        assert self._refs_by_def is not None
        locs = [defn.written_at]
        for r in self._refs_by_def.get(defn, ()):
            locs.append(r.location)
        return list(dict.fromkeys(locs))

    def has_name_at(self, location: SourceLocation) -> bool:
        """Whether the name of a known symbol is written at *location*."""
        at = (location.filename, location.line, location.column)
        return self.name_at(*at) is not None or self.ref_at(*at) is not None

    def occurrences(self, defn: SymbolDef) -> list[tuple[str, SourceLocation]]:
        """Every place *defn* is named, and the name used there.

        That includes the definitions that share its name by construction,
        and an import's alias for it.
        """
        named = self.renamed_with(defn.origin)
        named += [
            d for d in self.definitions if d.alias_of is not None and d.origin in named
        ]
        return list(
            dict.fromkeys((d.name, loc) for d in named for loc in self.all_locations(d))
        )

    def renamed_with(self, defn: SymbolDef) -> list[SymbolDef]:
        """*defn* and every definition that has to change its name with it.

        Those are the linked definitions, and any other that a name of these
        also refers to: `import M (P)` names both the type and the
        constructor `P`.
        """
        self._ensure_ref_indexes()
        self._ensure_def_indexes()
        assert self._refs_by_def is not None
        assert self._refs_by_line is not None
        links: dict[SymbolDef, list[SymbolDef]] = {}
        for first, second in self.linked:
            links.setdefault(first, []).append(second)
            links.setdefault(second, []).append(first)
        found = {defn: None}
        pending = [defn]
        while pending:
            current = pending.pop()
            others = list(links.get(current, ()))
            names = [
                r.location for r in self._refs_by_def.get(current, ()) if not r.label
            ]
            for loc in (current.written_at, *names):
                line = (loc.filename, loc.line)
                others += [
                    d for d in self._names_by_line.get(line, ()) if d.written_at == loc
                ]
                others += [
                    r.definition
                    for r in self._refs_by_line.get(line, ())
                    if r.location == loc and not r.label
                ]
            for other in others:
                if other not in found:
                    found[other] = None
                    pending.append(other)
        return list(found)


class SymbolTableBuilder:
    """Walk an AST and build a SymbolTable."""

    def __init__(self) -> None:
        self.table = SymbolTable()
        self._module_export_scopes: dict[str, Scope] = {}
        self._module_local_scopes: dict[str, Scope] = {}
        self._global_scope = Scope()
        # What a definition declares inside itself.
        self._params: dict[SymbolDef, dict[str, SymbolDef]] = {}
        self._fields: dict[SymbolDef, dict[str, SymbolDef]] = {}
        self._constructors: dict[SymbolDef, list[SymbolDef]] = {}
        self._types_of_constructors: dict[SymbolDef, SymbolDef] = {}
        # Each type definition by the scope the checker gives it, "Module.Type".
        self._types: dict[str, SymbolDef] = {}
        # Labels in `r with (label: value)`, and each method call's labels by
        # where the method's name is written.
        self._update_labels: set[SourceLocation] = set()
        self._method_labels: dict[SourceLocation, list[CallArg]] = {}

    def build(
        self,
        program: Program,
        filename: str = "<unknown>",
        modules: dict[str, Program] | None = None,
    ) -> SymbolTable:
        """Build a symbol table from a program and its imported modules."""
        modules = modules or {}
        global_scope = self._global_scope = Scope()
        self._module_export_scopes = {}
        self._module_local_scopes = {}

        # First pass: collect module export scopes for qualified/member access.
        for mod_name, mod_program in modules.items():
            export_scope = Scope()
            self._collect_definitions(
                mod_program,
                export_scope,
                mod_name,
                exported_only=True,
                record=False,
            )
            self._module_export_scopes[mod_name] = export_scope
            self.table.module_scopes[mod_name] = export_scope

        # Propagate `export import` re-exports into module export scopes.
        changed = True
        while changed:
            changed = False
            for mod_name, mod_program in modules.items():
                export_scope = self._module_export_scopes[mod_name]
                for defn in mod_program.definitions:
                    if not (isinstance(defn, ImportStatement) and defn.exported):
                        continue
                    src_scope = self._module_export_scopes.get(defn.module_name)
                    if src_scope is None:
                        continue
                    if defn.items is None:
                        reexported = src_scope.exported()
                    else:
                        reexported = [
                            named
                            for item in defn.items
                            for named in self._imported_by(item, src_scope)
                        ]
                    for sym_name, sym in reexported:
                        space = (
                            export_scope.types
                            if sym.kind in _TYPE_KINDS
                            else export_scope.bindings
                        )
                        if sym_name not in space:
                            space[sym_name] = sym
                            changed = True

        # Second pass: build local module scopes with import visibility.
        for mod_name, mod_program in modules.items():
            mod_scope = Scope()
            self._bind_imports(mod_program, mod_scope, modules)
            # Reuse export-scope SymbolDef objects so semantic locations
            # do not depend on duplicate dataclass construction staying
            # bit-identical across passes.
            for sym_name, sym in self._module_export_scopes[mod_name].exported():
                mod_scope.bind(sym_name, sym)
                self.table.definitions.append(sym)
            self._collect_definitions(
                mod_program,
                mod_scope,
                mod_name,
                private_only=True,
            )
            self._module_local_scopes[mod_name] = mod_scope

        # Third pass: bind imports and definitions in the focused program.
        self._bind_imports(program, global_scope, modules)
        self._collect_definitions(program, global_scope, "")

        # Fourth pass: resolve references in all modules.
        for mod_name, mod_program in modules.items():
            self._resolve_program(mod_program, self._module_local_scopes[mod_name])

        # Resolve references in main program
        self._resolve_program(program, global_scope)

        return self.table

    def add_member_uses(
        self, module: str | None, uses: Iterable[tuple[SourceLocation, str, str]]
    ) -> None:
        """Record the fields and methods the type checker resolved.

        *uses* are the ``member_uses`` of the checker that checked *module*
        (``None`` for the focused program).
        """
        scope = (
            self._global_scope
            if module is None
            else self._module_local_scopes.get(module, Scope())
        )
        uses = dict.fromkeys(uses)
        builtin = {location for location, owner, name in uses if not (owner or name)}
        if builtin:
            self.table.references[:] = [
                ref for ref in self.table.references if ref.location not in builtin
            ]
        for location, owner, name in uses:
            self.table.unresolved_members.pop(location, None)
            if owner:
                type_def = self._types.get(owner)
                field_def = self._fields[type_def].get(name) if type_def else None
                if field_def is not None:
                    self.table.add_reference(
                        SymbolRef(
                            name, location, field_def, location in self._update_labels
                        )
                    )
                continue
            function = scope.bindings.get(name)
            for arg in self._method_labels.get(location, ()):
                self._resolve_argument_label(arg, function)
            if function is not None:
                self.table.add_reference(SymbolRef(name, location, function))

    @staticmethod
    def _program_has_explicit_exports(program: Program) -> bool:
        """Return whether a module uses explicit export markers."""
        return any(
            isinstance(defn, (FunctionDef, TypeDef, TypeAlias, ImportStatement))
            and bool(getattr(defn, "exported", False))
            for defn in program.definitions
        )

    def _bind_imports(
        self, program: Program, scope: Scope, modules: dict[str, Program]
    ) -> None:
        """Bind names made visible by import statements into one scope."""
        resolved: set[str] = set()
        for defn in program.definitions:
            if isinstance(defn, ImportStatement):
                self._bind_import(defn, scope, modules, resolved)

    def _bind_import(
        self,
        import_stmt: ImportStatement,
        scope: Scope,
        modules: dict[str, Program],
        resolved: set[str],
        *,
        direct: bool = True,
    ) -> None:
        """Bind one import statement using the same visibility rules as typecheck.

        What an imported module imports in turn is not *direct*: the program
        sees its types, and may not name its functions; one that no other
        import provides is bound all the same, so the editor can find it.
        """
        module_name = import_stmt.module_name
        mod_program = modules.get(module_name)
        if mod_program is not None and module_name not in resolved:
            resolved.add(module_name)
            for defn in mod_program.definitions:
                if isinstance(defn, ImportStatement):
                    self._bind_import(defn, scope, modules, resolved, direct=False)

        module_def = SymbolDef(
            import_stmt._source_name or module_name,
            import_stmt.location,
            "module",
            module_name=module_name,
            name_location=import_stmt._name_location,
        )
        if direct:
            self.table.definitions.append(module_def)
        export_scope = self._module_export_scopes.get(module_name, Scope())
        if import_stmt.items is not None:
            for item in import_stmt.items if direct else ():
                for name, sym in self._imported_by(item, export_scope):
                    scope.bind(name, sym)
                    if sym.alias_of is not None and name == item.alias:
                        self.table.definitions.append(sym)
                        sym = sym.alias_of
                    if sym.name == item.name and item.location is not None:
                        self.table.add_reference(
                            SymbolRef(item.name, item.location, sym)
                        )
            return

        if import_stmt.alias is None:
            for name, sym in export_scope.exported():
                if sym.kind == "function" and not (
                    binds_unqualified(mod_program, name)
                    if direct
                    else name not in scope.bindings
                    and name not in ALWAYS_AVAILABLE_BUILTINS
                ):
                    continue
                scope.bind(name, sym)
        if direct and import_stmt.alias is None:
            scope.bind(module_name, module_def)
        elif direct:
            alias_def = SymbolDef(
                import_stmt.alias or module_name,
                import_stmt.location,
                "module",
                module_name=module_name,
                name_location=import_stmt._alias_location,
            )
            self._define(scope, alias_def)

    def _imported_by(
        self, item: ImportItem, export_scope: Scope
    ) -> list[tuple[str, SymbolDef]]:
        """The names a selective import's *item* binds, and what to."""
        found = [
            sym
            for sym in (
                export_scope.types.get(item.name),
                export_scope.bindings.get(item.name),
            )
            if sym is not None
        ]
        if item.alias is not None:
            return [
                (
                    item.alias,
                    SymbolDef(
                        item.alias,
                        item.location or sym.location,
                        sym.kind,
                        name_location=item._alias_location,
                        alias_of=sym,
                    ),
                )
                for sym in found
            ]
        # A type brings its constructors.
        return [(item.name, sym) for sym in found] + [
            (constructor.name, constructor)
            for sym in found
            for constructor in self._constructors.get(sym.origin, ())
            if constructor not in found
        ]

    def _collect_definitions(
        self,
        program: Program,
        scope: Scope,
        module: str,
        *,
        exported_only: bool = False,
        private_only: bool = False,
        record: bool = True,
    ) -> None:
        """First pass: collect function, type, and constructor definitions."""
        has_explicit_exports = self._program_has_explicit_exports(program)

        def define(sym: SymbolDef) -> None:
            scope.bind(sym.name, sym)
            if record:
                self.table.definitions.append(sym)

        for defn in program.definitions:
            if isinstance(defn, FunctionDef | TypeDef | TypeAlias):
                if exported_only and has_explicit_exports and not defn.exported:
                    continue
                if private_only and (not has_explicit_exports or defn.exported):
                    continue
            if isinstance(defn, FunctionDef):
                function = _function_symbol(defn)
                self._params[function] = {
                    param.name: param for param in _parameter_symbols(defn.params)
                }
                define(function)
            elif isinstance(defn, TypeDef):
                type_def = _named_symbol(defn, "type")
                define(type_def)
                self._types[f"{module}.{defn.name}"] = type_def
                self._fields[type_def] = _field_symbols(defn)
                self._constructors[type_def] = []
                for variant in defn.variants:
                    constructor = _named_symbol(variant, "constructor")
                    define(constructor)
                    self._constructors[type_def].append(constructor)
                    self._types_of_constructors[constructor] = type_def
                    if variant.name == defn.name:
                        self.table.linked.append((type_def, constructor))
            elif isinstance(defn, TypeAlias):
                define(_named_symbol(defn, "type"))
            elif isinstance(defn, ModuleConstant):
                # Module constants are never exported, so they belong to the
                # module's own scope and never to its export scope.
                if not exported_only:
                    define(_named_symbol(defn, "variable"))
            elif isinstance(defn, TraitDef):
                # The checker keeps traits to their module as well, but the
                # editor still finds one an importer names.
                if not private_only:
                    define(_named_symbol(defn, "trait"))
                if exported_only:
                    continue
                for method in defn.methods:
                    signature = _named_symbol(method, "method")
                    self._params[signature] = {
                        param.name: param for param in _parameter_symbols(method.params)
                    }
                    known = scope.bindings.get(method.name)
                    if known is not None and known.kind == "method":
                        # A call dispatches on its receiver to either trait.
                        self.table.linked.append((known, signature))
                        self.table.definitions.append(signature)
                    else:
                        define(signature)

    def _resolve_program(self, program: Program, scope: Scope) -> None:
        """Resolve all identifier references in a program."""
        for defn in program.definitions:
            if isinstance(defn, FunctionDef):
                self._resolve_function(defn, scope, _function_symbol(defn))
            elif isinstance(defn, TypeAlias):
                self._resolve_type_annotation(
                    defn.target_type, self._type_param_scope(defn, scope)
                )
            elif isinstance(defn, ModuleConstant):
                # The initializer is a literal and names nothing, but the
                # annotation can name a user type, which rename and
                # find-references have to see.
                if defn.type_annotation is not None:
                    self._resolve_type_annotation(defn.type_annotation, scope)
            elif isinstance(defn, TypeDef):
                self._resolve_type_def(defn, scope)
            elif isinstance(defn, TraitDef):
                self._resolve_trait_def(defn, scope)
            elif isinstance(defn, ImplDef):
                self._resolve_impl_def(defn, scope)
            elif isinstance(defn, TestBlock):
                # Walk the test-block body so ``assert`` expressions and
                # any other statements in the block get their references
                # resolved.  Without this, the ``AssertStatement`` case
                # added for F-0018 would be unreachable from the public
                # ``build_symbol_table`` entry point.
                test_scope = scope.child()
                self._resolve_statements(defn.body, test_scope)

    def _type_param_scope(
        self, defn: FunctionDef | TypeDef | TypeAlias, parent_scope: Scope
    ) -> Scope:
        """A scope that binds the type parameters *defn* declares."""
        scope = parent_scope.child()
        for name, location in zip(defn.type_params, defn._type_param_locations):
            self._define(scope, SymbolDef(name, location, "type parameter"))
        return scope

    def _define(self, scope: Scope, defn: SymbolDef) -> None:
        scope.bind(defn.name, defn)
        self.table.definitions.append(defn)

    def _refer(
        self,
        name: str,
        location: SourceLocation | None,
        defn: SymbolDef | None,
        *,
        label: bool = False,
    ) -> None:
        """Record that *name* at *location* means *defn*, if both are known."""
        if defn is not None and location is not None:
            self.table.add_reference(SymbolRef(name, location, defn, label))

    def _resolve_type_def(self, defn: TypeDef, parent_scope: Scope) -> None:
        """Resolve references within a type definition."""
        scope = self._type_param_scope(defn, parent_scope)
        fields = _field_symbols(defn)
        self.table.definitions.extend(fields.values())
        for variant in defn.variants:
            for (name, field_type), location in zip(
                variant.fields, variant._field_locations
            ):
                if location != fields[name].location:
                    # `x.name` reads the field of whichever variant `x` is.
                    self._refer(name, location, fields[name])
                self._resolve_type_annotation(field_type, scope)
            for default in variant.field_defaults.values():
                self._resolve_expr(default, parent_scope)

    def _resolve_function(
        self, func: FunctionDef, parent_scope: Scope, symbol: SymbolDef | None
    ) -> None:
        """Resolve references within the function that defines *symbol*."""
        self._refer(func.name, func._closing_location, symbol)
        type_scope = self._type_param_scope(func, parent_scope)
        for param, bounds in func.type_param_bounds.items():
            for bound, location in zip(bounds, func._bound_locations.get(param, ())):
                self._refer(bound, location, parent_scope.lookup_type(bound))

        func_scope = type_scope.child()
        self._resolve_parameters(func.params, func_scope)
        self._resolve_type_annotation(func.return_type, type_scope)

        for requires in func.specs.requires:
            self._resolve_expr(requires.condition, func_scope)
        for ensures in func.specs.ensures:
            ensures_scope = func_scope.child()
            ensures_scope.hide("result")
            self._resolve_expr(ensures.condition, ensures_scope)
        for example in func.specs.examples:
            self._resolve_expr(example.input_expr, parent_scope)
            if example.output_expr is not None:
                self._resolve_expr(example.output_expr, parent_scope)

        # Resolve body
        self._resolve_statements(func.body, func_scope)

    def _resolve_parameters(self, params: list[Parameter], scope: Scope) -> None:
        """Bind parameters in *scope* and resolve their types and defaults."""
        for param, symbol in zip(params, _parameter_symbols(params)):
            self._define(scope, symbol)
            # A bare `self` writes no type: its type has the place of the
            # impl's own type name, or of `self` in a trait.
            written, name = param.param_type.location, param.location
            if (written.line, written.column) > (name.line, name.column):
                self._resolve_type_annotation(param.param_type, scope)
            if param.default_value is not None:
                self._resolve_expr(param.default_value, scope)

    def _resolve_trait_def(self, trait: TraitDef, parent_scope: Scope) -> None:
        """Resolve references within a trait definition."""
        for method in trait.methods:
            self._resolve_parameters(method.params, parent_scope.child())
            self._resolve_type_annotation(method.return_type, parent_scope)

    def _resolve_impl_def(self, impl: ImplDef, parent_scope: Scope) -> None:
        """Resolve references within an impl block."""
        self._refer(
            impl.trait_name,
            impl._name_location,
            parent_scope.lookup_type(impl.trait_name),
        )
        self._refer(
            impl.target_type,
            impl._target_location,
            parent_scope.lookup_type(impl.target_type),
        )
        for method in impl.methods:
            declared = parent_scope.bindings.get(method.name)
            if declared is not None and declared.kind != "method":
                declared = None
            self._refer(method.name, method._name_location, declared)
            self._resolve_function(method, parent_scope, declared)

    def _resolve_type_annotation(
        self, type_annot: TypeAnnotation, scope: Scope
    ) -> None:
        """Resolve symbol references that appear inside a type annotation."""
        if isinstance(type_annot, SimpleType):
            self._refer(
                type_annot.name, type_annot.location, scope.lookup_type(type_annot.name)
            )
            for param in type_annot.type_params:
                self._resolve_type_annotation(param, scope)
        elif isinstance(type_annot, FunctionType):
            for param_type in type_annot.param_types:
                self._resolve_type_annotation(param_type, scope)
            self._resolve_type_annotation(type_annot.return_type, scope)

    def _resolve_statements(self, stmts: list[Statement], scope: Scope) -> None:
        for stmt in stmts:
            self._resolve_statement(stmt, scope)

    def _resolve_statement(self, stmt: Statement, scope: Scope) -> None:
        if isinstance(stmt, (LetStatement, VarStatement)):
            if stmt.type_annotation is not None:
                self._resolve_type_annotation(stmt.type_annotation, scope)
            self._resolve_expr(stmt.value, scope)
            self._define(scope, _named_symbol(stmt, "variable"))

        elif isinstance(stmt, TupleDestructureStatement):
            self._resolve_type_annotation(stmt.type_annotation, scope)
            self._resolve_expr(stmt.value, scope)
            for name, location in zip(stmt.names, stmt._name_locations):
                self._define(
                    scope,
                    SymbolDef(name, stmt.location, "variable", name_location=location),
                )

        elif isinstance(stmt, PatternDestructureStatement):
            self._resolve_type_annotation(stmt.type_annotation, scope)
            self._resolve_expr(stmt.value, scope)
            self._bind_pattern(stmt.pattern, scope, {})

        elif isinstance(stmt, AssignStatement):
            # The target is a reference to an existing variable
            self._refer(stmt.target, stmt.location, scope.lookup(stmt.target))
            self._resolve_expr(stmt.value, scope)

        elif isinstance(stmt, IndexAssignStatement):
            # ``arr[i] = value``: all three sub-expressions contain
            # identifier uses we want to record so rename / find-references
            # see them.  Before #663 these references were silently
            # dropped.
            self._resolve_expr(stmt.target, scope)
            self._resolve_expr(stmt.index, scope)
            self._resolve_expr(stmt.value, scope)

        elif isinstance(stmt, FieldAssignStatement):
            # ``obj.field = value``: the target expression walks through
            # the normal expression resolver (which records the ``obj``
            # reference); the RHS is resolved separately.  Which type's
            # field it is, the checker says (``add_member_uses``).
            self._note_member(stmt.field_name, stmt._name_location)
            self._resolve_expr(stmt.target, scope)
            self._resolve_expr(stmt.value, scope)

        elif isinstance(stmt, AssertStatement):
            # ``assert cond`` inside a ``test`` block: the condition
            # expression may reference bindings that need resolving
            # (and renaming) just like any other expression.
            self._resolve_expr(stmt.expression, scope)

        elif isinstance(stmt, ReturnStatement):
            if stmt.value:
                self._resolve_expr(stmt.value, scope)

        elif isinstance(stmt, ExpressionStatement):
            self._resolve_expr(stmt.expression, scope)

        elif isinstance(stmt, IfStatement):
            self._resolve_expr(stmt.condition, scope)
            self._resolve_statements(stmt.then_body, scope.child())
            if stmt.else_body:
                self._resolve_statements(stmt.else_body, scope.child())
            for elif_cond, elif_body in getattr(stmt, "elif_clauses", []):
                self._resolve_expr(elif_cond, scope)
                self._resolve_statements(elif_body, scope.child())

        elif isinstance(stmt, WhileStatement):
            self._resolve_expr(stmt.condition, scope)
            self._resolve_statements(stmt.body, scope.child())

        elif isinstance(stmt, ForStatement):
            self._resolve_type_annotation(stmt.var_type, scope)
            self._resolve_expr(stmt.iterable, scope)
            for_scope = scope.child()
            self._bind_loop_variable(stmt, for_scope)
            self._resolve_statements(stmt.body, for_scope)

        elif isinstance(stmt, MatchStatement):
            self._resolve_expr(stmt.scrutinee, scope)
            self._resolve_match_arms(stmt.arms, scope)

    def _bind_loop_variable(
        self, loop: ForStatement | ListComprehension, scope: Scope
    ) -> None:
        """Bind a loop's variable, unless the parser made it up.

        `for (a, b) in xs` binds a synthetic name that its body unpacks, which
        no source text spells.
        """
        if loop._name_location is not None:
            self._define(
                scope,
                SymbolDef(
                    loop.variable,
                    loop.location,
                    "variable",
                    name_location=loop._name_location,
                ),
            )

    def _resolve_match_arms(self, arms: list[MatchArm], scope: Scope) -> None:
        location = None
        bound: dict[str, SymbolDef] = {}
        for arm in arms:
            if arm.location != location:
                location = arm.location
                bound = {}
            arm_scope = scope.child()
            self._bind_pattern(arm.pattern, arm_scope, bound)
            if arm.guard:
                self._resolve_expr(arm.guard, arm_scope)
            self._resolve_statements(arm.body, arm_scope)

    def _bind_pattern(
        self, pattern: Pattern, scope: Scope, bound: dict[str, SymbolDef]
    ) -> None:
        """Bind variables introduced by a match pattern.

        *bound* holds the variables of the alternatives before this one: every
        alternative of `| A(x) | B(x) -> ...` binds the same variables.
        """
        if isinstance(pattern, VariablePattern):
            if pattern.name != "_":
                self._bind_pattern_name(
                    pattern.name, pattern.location, pattern.location, scope, bound
                )
        elif isinstance(pattern, ConstructorPattern):
            # The constructor name is a reference
            ctor_def = scope.lookup(pattern.constructor)
            self._refer(pattern.constructor, pattern.location, ctor_def)
            for name, location, value in zip(
                pattern.field_names or (),
                pattern._field_name_locations,
                pattern.subpatterns,
            ):
                self._note_label(location, value)
                self._resolve_field_label(name, location, ctor_def)
            for sub in pattern.subpatterns:
                self._bind_pattern(sub, scope, bound)
        elif isinstance(pattern, ListPattern):
            # ``[x, y, ...rest]``: each element is itself a pattern and
            # may bind variables into the arm scope.  Previously the
            # resolver ignored list patterns entirely and the bindings
            # were invisible to rename / go-to-definition (F-0019).
            for elem in pattern.elements:
                self._bind_pattern(elem, scope, bound)
        elif isinstance(pattern, TuplePattern):
            # ``(a, b)``: each element is a pattern that may bind into the
            # arm scope, exactly like a list pattern's elements.
            for elem in pattern.elements:
                self._bind_pattern(elem, scope, bound)
        elif isinstance(pattern, RestPattern):
            # ``...rest`` binds ``rest`` to the tail slice; anonymous
            # ``...`` has ``name is None`` and binds nothing.
            if pattern.name is not None:
                self._bind_pattern_name(
                    pattern.name,
                    pattern.location,
                    pattern._name_location or pattern.location,
                    scope,
                    bound,
                )

    def _bind_pattern_name(
        self,
        name: str,
        location: SourceLocation,
        name_location: SourceLocation,
        scope: Scope,
        bound: dict[str, SymbolDef],
    ) -> None:
        known = bound.get(name)
        if known is None:
            bound[name] = SymbolDef(
                name, location, "variable", name_location=name_location
            )
            self._define(scope, bound[name])
        else:
            scope.bind(name, known)
            self._refer(name, name_location, known)

    def _note_label(
        self, location: SourceLocation | None, value: Expression | Pattern
    ) -> None:
        """Note whether the label at *location* is written without its value."""
        if location is not None and value.location == location:
            self.table.shared_labels.add(location)

    def _note_member(self, name: str, location: SourceLocation | None) -> None:
        """Note a name that only the type checker can resolve."""
        if location is not None:
            self.table.unresolved_members[location] = name

    def _resolve_field_label(
        self,
        name: str,
        location: SourceLocation | None,
        constructor: SymbolDef | None,
    ) -> None:
        """Resolve the field a constructor's argument or pattern names."""
        type_def = (
            self._types_of_constructors.get(constructor.origin)
            if constructor is not None
            else None
        )
        if type_def is None:
            self._note_member(name, location)
        else:
            self._refer(name, location, self._fields[type_def].get(name), label=True)

    def _resolve_argument_label(self, arg: CallArg, function: SymbolDef | None) -> None:
        """Resolve the parameter a call's argument names."""
        if arg.name is None or arg._name_location is None:
            return
        self.table.unresolved_members.pop(arg._name_location, None)
        if function is not None:
            params = self._params.get(function.origin)
            if params is None:
                self._note_member(arg.name, arg._name_location)
            else:
                self._refer(
                    arg.name, arg._name_location, params.get(arg.name), label=True
                )

    def _resolve_expr(self, expr: Expression, scope: Scope) -> None:
        """Resolve identifier references in an expression."""
        if expr is None:
            return

        if isinstance(expr, (Identifier, TypeIdentifier)):
            self._refer(expr.name, expr.location, scope.lookup(expr.name))

        elif isinstance(expr, FunctionCall):
            self._resolve_call(expr, scope)

        elif isinstance(expr, FieldAccess):
            # Module.member or record.field
            member_def = self._module_member(expr, scope)
            if member_def is not None:
                assert isinstance(expr.target, (Identifier, TypeIdentifier))
                self._refer(
                    expr.target.name,
                    expr.target.location,
                    scope.lookup_module(expr.target.name),
                )
                self._refer(expr.field_name, expr.name_location, member_def)
            else:
                self._note_member(expr.field_name, expr.name_location)
                self._resolve_expr(expr.target, scope)

        elif isinstance(expr, LambdaExpr):
            lam_scope = scope.child()
            self._resolve_parameters(expr.params, lam_scope)
            if expr.return_type is not None:
                self._resolve_type_annotation(expr.return_type, scope)
            if expr.body:
                self._resolve_expr(expr.body, lam_scope)
            if expr.block_body:
                self._resolve_statements(expr.block_body, lam_scope)

        elif isinstance(expr, MatchExpr):
            self._resolve_expr(expr.scrutinee, scope)
            self._resolve_match_arms(expr.arms, scope)

        elif isinstance(expr, ListComprehension):
            self._resolve_type_annotation(expr.var_type, scope)
            self._resolve_expr(expr.iterable, scope)
            element_scope = scope.child()
            self._bind_loop_variable(expr, element_scope)
            if expr.condition is not None:
                self._resolve_expr(expr.condition, element_scope)
            self._resolve_expr(expr.element_expr, element_scope)

        elif isinstance(expr, ConstructorCall):
            ctor_def = scope.lookup(expr.constructor)
            self._refer(expr.constructor, expr.location, ctor_def)
            for name, location, value in zip(
                expr.argument_names or (),
                expr._argument_name_locations,
                expr.arguments,
            ):
                if name is not None:
                    self._note_label(location, value)
                    self._resolve_field_label(name, location, ctor_def)
            for ctor_arg in expr.arguments:
                self._resolve_expr(ctor_arg, scope)

        elif isinstance(expr, Pipeline):
            self._resolve_expr(expr.initial, scope)
            for stage in expr.stages:
                self._resolve_call(stage.as_call(), scope)

        elif isinstance(expr, WithExpr):
            self._resolve_expr(expr.target, scope)
            for (name, value), location in zip(
                expr.updates, expr._field_name_locations
            ):
                self._note_member(name, location)
                self._note_label(location, value)
                self._update_labels.add(location)
                self._resolve_expr(value, scope)

        elif isinstance(expr, MapLiteral):
            for entry in expr.entries:
                self._resolve_expr(entry.key, scope)
                self._resolve_expr(entry.value, scope)

        else:
            # For other expression types, recurse into sub-expressions
            self._resolve_subexpressions(expr, scope)

    def _module_member(self, expr: FieldAccess, scope: Scope) -> SymbolDef | None:
        """The function `Module.name` means, or None if *expr* is not one."""
        if not isinstance(expr.target, (Identifier, TypeIdentifier)):
            return None
        module_def = scope.lookup_module(expr.target.name)
        if module_def is None:
            return None
        exports = self._module_export_scopes.get(
            module_def.module_name or module_def.name
        )
        return exports.bindings.get(expr.field_name) if exports is not None else None

    def _resolve_call(self, call: FunctionCall, scope: Scope) -> None:
        """Resolve a call's callee, its arguments and their labels."""
        callee = call.function
        if call._type_argument is not None:
            # `json_decode[User](text)`: the brackets are an index only when
            # the program defines the name before them itself.
            if isinstance(callee, IndexAccess) and not (
                isinstance(callee.target, Identifier)
                and scope.lookup(callee.target.name) is not None
            ):
                callee = callee.target
            self._resolve_type_annotation(call._type_argument, scope)
        self._resolve_expr(callee, scope)
        for arg in call.arguments:
            self._resolve_expr(arg.value, scope)
        labelled = [arg for arg in call.arguments if arg.name is not None]
        if not labelled:
            return
        function = None
        if isinstance(callee, Identifier):
            function = scope.lookup(callee.name)
        elif isinstance(callee, FieldAccess):
            function = self._module_member(callee, scope)
            if function is None and callee.name_location is not None:
                self._method_labels[callee.name_location] = labelled
        for arg in labelled:
            self._note_label(arg._name_location, arg.value)
            if function is None and arg.name is not None:
                self._note_member(arg.name, arg._name_location)
            else:
                self._resolve_argument_label(arg, function)

    def _resolve_subexpressions(self, expr: Expression, scope: Scope) -> None:
        """Generic handler: resolve all Expression-typed fields."""
        for attr_name in vars(expr):
            if attr_name.startswith("_"):
                continue
            val = getattr(expr, attr_name)
            if isinstance(val, Expression):
                self._resolve_expr(val, scope)
            elif isinstance(val, TypeAnnotation):
                self._resolve_type_annotation(val, scope)
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, Expression):
                        self._resolve_expr(item, scope)
                    elif isinstance(item, Statement):
                        self._resolve_statement(item, scope)


def _named_symbol(
    node: TypeDef
    | TypeAlias
    | TypeVariant
    | TraitDef
    | TraitMethodSig
    | FunctionDef
    | ModuleConstant
    | LetStatement
    | VarStatement,
    kind: str,
) -> SymbolDef:
    """The symbol a node declares under its own name."""
    return SymbolDef(node.name, node.location, kind, name_location=node._name_location)


def _function_symbol(defn: FunctionDef) -> SymbolDef:
    return _named_symbol(defn, "function")


def _parameter_symbols(params: list[Parameter]) -> list[SymbolDef]:
    return [SymbolDef(param.name, param.location, "parameter") for param in params]


def _field_symbols(defn: TypeDef) -> dict[str, SymbolDef]:
    """A type's fields by name; a name variants share is one field."""
    fields: dict[str, SymbolDef] = {}
    for variant in defn.variants:
        for (name, _type), location in zip(variant.fields, variant._field_locations):
            fields.setdefault(name, SymbolDef(name, location, "field"))
    return fields


def build_symbol_table(
    program: Program,
    filename: str = "<unknown>",
    modules: dict[str, Program] | None = None,
) -> SymbolTable:
    """Convenience function to build a symbol table."""
    builder = SymbolTableBuilder()
    return builder.build(program, filename, modules)
