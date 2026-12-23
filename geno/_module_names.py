"""What the names of a compiled project's modules stand for.

A function or constructor can reach a module through several re-exports and
under an alias, and two modules can give one name to different things. So the
compilers identify a definition by the module that makes it and its name
there, and resolve every imported and re-exported name to that once, before
they emit any module. The rules are the typechecker's
(``TypeChecker._build_module_import_summary`` and
``_apply_module_import_summary``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from .ast_nodes import (
    FunctionDef,
    ImportStatement,
    ModuleConstant,
    Program,
    TypeAlias,
    TypeDef,
    TypeVariant,
)
from .stdlib_scope import binds_unqualified


@dataclass(frozen=True)
class Symbol:
    """A function or constructor: the module defining it and its name there."""

    module: str
    name: str
    definition: FunctionDef | TypeVariant = field(compare=False, repr=False)


@dataclass(frozen=True)
class TypeSymbol:
    """A type or type alias: the module defining it and its name there."""

    module: str
    name: str
    definition: TypeDef | TypeAlias = field(compare=False, repr=False)


@dataclass
class ModuleNames:
    """The functions and constructors one module defines, exports and imports."""

    own: list[str] = field(default_factory=list)
    # What an importer reaches: every definition of a module without export
    # markers, and only the exported ones of a module with one.
    exports: dict[str, Symbol] = field(default_factory=dict)
    # The exported types and their constructors, which a selective import of
    # the type's name binds.
    exported_types: dict[str, dict[str, Symbol]] = field(default_factory=dict)
    # What the module's imports bind unqualified.
    imports: dict[str, Symbol] = field(default_factory=dict)
    # The modules reachable qualified, by alias or module name.
    namespaces: dict[str, str] = field(default_factory=dict)
    # The types and aliases the module's annotations can name, and those an
    # importer's can.
    types: dict[str, TypeSymbol] = field(default_factory=dict)
    type_exports: dict[str, TypeSymbol] = field(default_factory=dict)


def resolve_module_names(
    modules: Iterable[tuple[str, Program]],
) -> dict[str, ModuleNames]:
    """Resolve the names of *modules*, given with dependencies first."""
    resolved: dict[str, ModuleNames] = {}
    for module, program in modules:
        resolved[module] = _resolve_module(module, program, resolved)
    return resolved


def _resolve_module(
    module: str, program: Program, resolved: Mapping[str, ModuleNames]
) -> ModuleNames:
    names = ModuleNames()
    has_exports = any(
        isinstance(defn, (FunctionDef, TypeAlias, TypeDef, ImportStatement))
        and defn.exported
        for defn in program.definitions
    )
    # A module constant is a local name too: it hides an import, as a function
    # of the module does.
    local = {
        defn.name for defn in program.definitions if isinstance(defn, ModuleConstant)
    }
    ambiguous: set[str] = set()
    # Imports first: a module's own definition wins over a name it re-exports,
    # wherever the `export import` is written.
    for defn in sorted(
        program.definitions, key=lambda defn: not isinstance(defn, ImportStatement)
    ):
        if isinstance(defn, (TypeAlias, TypeDef)):
            names.types[defn.name] = TypeSymbol(module, defn.name, defn)
            if defn.exported or not has_exports:
                names.type_exports[defn.name] = names.types[defn.name]
        if isinstance(defn, FunctionDef):
            names.own.append(defn.name)
            if defn.exported or not has_exports:
                names.exports[defn.name] = Symbol(module, defn.name, defn)
        elif isinstance(defn, TypeDef):
            constructors = {
                variant.name: Symbol(module, variant.name, variant)
                for variant in defn.variants
            }
            names.own.extend(constructors)
            if defn.exported or not has_exports:
                names.exports.update(constructors)
                names.exported_types[defn.name] = constructors
        elif isinstance(defn, ImportStatement):
            source = resolved.get(defn.module_name)
            if source is None:
                continue
            bound, types = _imported_symbols(defn, source)
            type_names = _imported_types(defn, source)
            if defn.exported:
                names.exports.update(bound)
                names.exported_types.update(types)
                names.type_exports.update(type_names)
            if defn.items is None:
                names.namespaces[defn.alias or defn.module_name] = defn.module_name
            if defn.alias is not None:
                continue
            names.types.update(type_names)
            for name, symbol in bound.items():
                is_function = isinstance(symbol.definition, FunctionDef)
                if (
                    is_function
                    and defn.items is None
                    and not binds_unqualified(symbol.definition, name)
                ):
                    continue  # see geno/stdlib_scope.py
                if is_function and names.imports.get(name, symbol) != symbol:
                    # The typechecker rejects an unqualified use.
                    ambiguous.add(name)
                names.imports[name] = symbol
    for name in local.union(names.own, ambiguous):
        names.imports.pop(name, None)
    return names


def _imported_symbols(
    statement: ImportStatement, source: ModuleNames
) -> tuple[dict[str, Symbol], dict[str, dict[str, Symbol]]]:
    """The names *statement* gives the exports of *source*, and its types."""
    if statement.items is None:
        return source.exports, source.exported_types
    bound: dict[str, Symbol] = {}
    types: dict[str, dict[str, Symbol]] = {}
    for item in statement.items:
        symbol = source.exports.get(item.name)
        constructors = source.exported_types.get(item.name)
        if constructors is not None and item.alias is None:
            types[item.name] = constructors
            bound.update(constructors)
        elif constructors is not None:
            # An alias of a type stands for its constructor of the same name.
            if item.name in constructors:
                bound[item.local_name] = constructors[item.name]
        elif symbol is not None:
            bound[item.local_name] = symbol
    return bound, types


def _imported_types(
    statement: ImportStatement, source: ModuleNames
) -> dict[str, TypeSymbol]:
    """The names *statement* gives the types and aliases *source* exports."""
    if statement.items is None:
        return source.type_exports
    return {
        item.local_name: source.type_exports[item.name]
        for item in statement.items
        if item.name in source.type_exports
    }
