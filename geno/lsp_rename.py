"""Renaming a symbol across a project, for the language server.

A rename edits every name that refers to a definition. It is planned from the
symbol table and the type checker, applied to a copy of the project, and then
checked: every name in the edited project has to refer to the same definition
as before, and a project that passed ``geno check`` has to pass it still. A
rename that fails either test is refused (:class:`RenameRefused`), and so is
one of a name the project does not define itself.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .ast_nodes import Program
from .lexer import LexerError
from .parser_base import ParseError, ParseErrors
from .stdlib_scope import STDLIB_DIR
from .symbol_table import SymbolDef, SymbolTable, SymbolTableBuilder, build_symbol_table
from .tokens import KEYWORDS, SourceLocation

if TYPE_CHECKING:
    from .dependency_graph import DependencyGraph

_CAPITALIZED_KINDS = frozenset(
    {"type", "trait", "constructor", "module", "type parameter"}
)
# Kinds that only a scope or a type can see, so that a builtin of the same
# name keeps its meaning elsewhere.
_LOCAL_KINDS = frozenset({"variable", "parameter", "field", "type parameter"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# Resolves the project of the file at a path, with the given files replaced.
Loader = Callable[[Path, Mapping[Path, str]], "ProjectSymbols"]


class RenameRefused(Exception):
    """Why a rename cannot be done, in words for the user."""


@dataclass(frozen=True)
class Edit:
    """Replace ``[column, end_column)`` on ``line`` (all 1-based) with ``text``."""

    line: int
    column: int
    end_column: int
    text: str


@dataclass(frozen=True)
class SourceFile:
    path: Path
    source: str
    # Where the file comes from, when it is not the project's own.
    provider: str | None = None


@dataclass
class ProjectSymbols:
    """The names in a project and, once checked, what each refers to."""

    # The document the project was loaded for.
    path: Path
    table: SymbolTable
    # By the filename that source locations carry.
    files: dict[str, SourceFile]
    # Why the project does not pass `geno check`; empty if it does.
    errors: list[str]
    # False when only one document of the project could be read.
    complete: bool = True

    def filename_of(self, path: Path) -> str | None:
        """The filename that locations in the file at *path* carry."""
        path = path.resolve()
        return next(
            (name for name, file in self.files.items() if file.path == path), None
        )


def load_document_symbols(
    program: Program, path: Path, source: str, error: str
) -> ProjectSymbols:
    """Resolve the names one document spells, when *error* hides its project."""
    filename = program.location.filename
    return ProjectSymbols(
        path,
        build_symbol_table(program, filename),
        {filename: SourceFile(path, source)},
        [error],
        complete=False,
    )


def load_project_symbols(graph: DependencyGraph, path: Path) -> ProjectSymbols:
    """Resolve every name in the project *graph* describes, and check it."""
    builder = SymbolTableBuilder()
    table = builder.build(
        Program(location=SourceLocation(1, 1, ""), definitions=[]), "", graph.parsed
    )
    files: dict[str, SourceFile] = {}
    for module, program in graph.parsed.items():
        resolved = graph.file_map[module]
        file_path = resolved.path.resolve()
        provider = None
        if file_path.parent == STDLIB_DIR:
            provider = "the standard library"
        elif resolved.is_dependency:
            provider = f"the dependency '{resolved.package_name}'"
        files[program.location.filename] = SourceFile(
            file_path, graph.original_sources[module], provider
        )
    return ProjectSymbols(path, table, files, _check(graph, builder))


def _check(graph: DependencyGraph, builder: SymbolTableBuilder) -> list[str]:
    """Check the project as `geno check` does and add what that resolves.

    A function that still lacks an example does not count as an error.
    """
    from .target_profile import TargetProfile, resolve_manifest_targets
    from .target_validation import (
        TargetValidationError,
        validate_default_run_lowering,
        validate_project_for_target,
    )
    from .typechecker import TypeChecker
    from .types import GenoTypeError, TypeErrors

    try:
        targets: list[str | None] = list(resolve_manifest_targets(graph.project.root))
    except ValueError as error:
        return [str(error)]
    for target in targets or [None]:
        profile = TargetProfile.load(target) if target is not None else None
        checker = TypeChecker(target_profile=profile, example_policy="off")
        checker.binding_types = []
        try:
            checker.check_project_graph(graph)
            if profile is not None:
                validate_project_for_target(graph, profile)
            else:
                validate_default_run_lowering(graph)
        except TypeErrors as errors:
            return [str(error.message) for error in errors.errors]
        except (
            GenoTypeError,
            TargetValidationError,
            ValueError,
            KeyError,
            RecursionError,
        ) as error:
            return [str(getattr(error, "message", error))]
        finally:
            for module, module_checker in checker.module_checkers.items():
                builder.add_member_uses(module, module_checker.member_uses)
    return []


def plan_rename(
    project: ProjectSymbols,
    load: Loader,
    read: Callable[[Path], str],
    at: SourceLocation,
    old_name: str,
    new_name: str,
    builtin_names: Iterable[str],
) -> dict[Path, list[Edit]]:
    """The edits, by file, that rename the symbol *old_name* names at *at*."""
    builtins = set(builtin_names)
    symbol, planned = _plan_in(project, load, at, old_name, new_name, builtins)
    edits = {path: set(file_edits) for path, file_edits in planned.items()}
    if symbol.kind not in ("variable", "type parameter"):
        definition = project.files[symbol.written_at.filename].path
        for path in _importers_beside(project, read, old_name):
            try:
                other = load(path, {})
            except (LexerError, ParseError, ParseErrors) as error:
                raise RenameRefused(
                    f"Cannot rename '{old_name}': {path.name} imports this program "
                    f"and has a syntax error: {_first_line(error)}"
                ) from error
            if not other.complete:
                raise RenameRefused(
                    f"Cannot rename '{old_name}': {path.name} imports this program "
                    f"and does not load: {other.errors[0]}"
                )
            filename = other.filename_of(definition)
            if filename is None:
                continue
            place = SourceLocation(
                symbol.written_at.line, symbol.written_at.column, filename
            )
            _, planned = _plan_in(other, load, place, old_name, new_name, builtins)
            for path, file_edits in planned.items():
                edits.setdefault(path, set()).update(file_edits)
    return {
        path: sorted(file_edits, key=lambda edit: (edit.line, edit.column))
        for path, file_edits in edits.items()
    }


def _importers_beside(
    project: ProjectSymbols, read: Callable[[Path], str], name: str
) -> list[Path]:
    """Files that import the project's modules and mention *name*, but are no part of it.

    Only a manifest lists every file that belongs together.
    """
    own = {file.path for file in project.files.values() if file.provider is None}
    modules = "|".join(re.escape(path.stem) for path in own)
    imports = re.compile(rf"^\s*(?:export\s+)?import\s+(?:{modules})\b", re.MULTILINE)
    mention = re.compile(rf"\b{re.escape(name)}\b")
    found = []
    for directory in sorted({path.parent for path in own}):
        for path in sorted(directory.glob("*.geno")):
            path = path.resolve()
            if path in own:
                continue
            try:
                text = read(path)
            except (OSError, UnicodeError):
                continue
            if imports.search(text) and mention.search(text):
                found.append(path)
    return found


def _plan_in(
    project: ProjectSymbols,
    load: Loader,
    at: SourceLocation,
    old_name: str,
    new_name: str,
    builtin_names: set[str],
) -> tuple[SymbolDef, dict[Path, list[Edit]]]:
    """The symbol at *at* and the edits that rename it in one project."""
    table = project.table
    symbol = table.symbol_at(at.filename, at.line, at.column)
    if symbol is None or symbol.name != old_name:
        if not project.errors:
            reason = "this program does not define it"
        elif project.complete:
            reason = (
                f"no definition found; the program has an error: {project.errors[0]}"
            )
        else:
            reason = f"the project does not load: {project.errors[0]}"
        raise RenameRefused(f"Cannot rename '{old_name}': {reason}")
    if new_name == old_name:
        return symbol, {}
    refusal = f"Cannot rename '{old_name}' to {new_name!r}"
    symbols = table.renamed_with(symbol)
    _reject_fixed_name(project, symbols, new_name, refusal)
    _reject_invalid_name(symbol, new_name, builtin_names, refusal)

    edits, moved = _edits(project, symbols, old_name, new_name, refusal)
    if project.errors:
        _reject_unresolved_use(project, symbol, refusal)
    sources = {
        project.files[filename].path: apply_edits(
            project.files[filename].source, file_edits
        )
        for filename, file_edits in edits.items()
    }
    try:
        renamed = load(project.path, sources)
    except (LexerError, ParseError, ParseErrors) as error:
        raise RenameRefused(
            f"{refusal}: that would be an error: {_first_line(error)}"
        ) from error
    if project.complete and not renamed.complete:
        raise RenameRefused(f"{refusal}: that would be an error: {renamed.errors[0]}")
    _reject_changed_bindings(table, renamed.table, edits, moved, refusal)
    if len(renamed.errors) > len(project.errors):
        added = [error for error in renamed.errors if error not in project.errors]
        raise RenameRefused(
            f"{refusal}: that would be an error: {(added or renamed.errors)[0]}"
        )
    return symbol, {
        project.files[filename].path: file_edits
        for filename, file_edits in edits.items()
    }


def _reject_fixed_name(
    project: ProjectSymbols, symbols: list[SymbolDef], new_name: str, refusal: str
) -> None:
    """Refuse to rename what something outside the program's text names."""
    for symbol in symbols:
        provider = project.files[symbol.location.filename].provider
        if provider is not None:
            raise RenameRefused(f"{refusal}: it is defined in {provider}")
        if symbol.kind == "module" and symbol.name == symbol.module_name:
            raise RenameRefused(
                f"{refusal}: a module has the name of its file; rename the file "
                "and its imports"
            )
        if symbol.kind == "function":
            functions = {
                defn.name
                for defn in project.table.definitions
                if defn.kind == "function"
                and defn.location.filename == symbol.location.filename
            }
            if _entry_points(functions) != _entry_points(
                functions - {symbol.name} | {new_name}
            ):
                raise RenameRefused(
                    f"{refusal}: a program starts from the function named `main`, "
                    "or from `init`, `update` and `render`"
                )


def _entry_points(functions: set[str]) -> set[str]:
    """Those of a module's *functions* that running it calls by name."""
    app = {"init", "update", "render"}
    return functions & ({"main"} | (app if app <= functions else set()))


def _reject_invalid_name(
    symbol: SymbolDef, new_name: str, builtin_names: set[str], refusal: str
) -> None:
    if not _NAME.fullmatch(new_name) or new_name == "_":
        raise RenameRefused(
            f"{refusal}: a name is made of ASCII letters, digits and underscores, "
            "and does not start with a digit"
        )
    if new_name in KEYWORDS:
        raise RenameRefused(f"{refusal}: '{new_name}' is a keyword")
    if symbol.kind in _CAPITALIZED_KINDS:
        if not new_name[0].isupper():
            raise RenameRefused(
                f"{refusal}: a {symbol.kind} name starts with an uppercase letter"
            )
    elif new_name[0].isupper():
        raise RenameRefused(
            f"{refusal}: a {symbol.kind} name starts with a lowercase letter "
            "or an underscore"
        )
    if new_name in builtin_names and symbol.kind not in _LOCAL_KINDS:
        raise RenameRefused(f"{refusal}: '{new_name}' is a builtin")


def _reject_unresolved_use(
    project: ProjectSymbols, symbol: SymbolDef, refusal: str
) -> None:
    """Refuse when an unchecked `.name` or `name:` could be the symbol.

    Only the type checker resolves those, and it stops at an error.
    """
    error = project.errors[0]
    if not project.complete and symbol.kind not in ("variable", "type parameter"):
        raise RenameRefused(f"{refusal}: the project does not load: {error}")
    if symbol.kind not in ("function", "method", "field", "parameter"):
        return
    for location, name in project.table.unresolved_members.items():
        if name == symbol.name:
            raise RenameRefused(
                f"{refusal}: an error keeps the use of '{name}' at "
                f"{_place(location)} from being resolved: {error}"
            )


def _edits(
    project: ProjectSymbols,
    symbols: list[SymbolDef],
    old_name: str,
    new_name: str,
    refusal: str,
) -> tuple[dict[str, list[Edit]], dict[SourceLocation, int]]:
    """The edits, and the column each variable of a split `x:` moves to.

    In `f(x:)` one token is both a label and the variable passed. When only
    one of them is renamed, the other is written out: `f(x: new)`.
    """
    table = project.table
    names: set[SourceLocation] = set()
    labels: set[SourceLocation] = set()
    for symbol in symbols:
        names.add(symbol.written_at)
        for ref in table.refs_for_def(symbol):
            (labels if ref.label else names).add(ref.location)

    edits: dict[str, list[Edit]] = {}
    moved: dict[SourceLocation, int] = {}
    for location in names | labels:
        file = project.files[location.filename]
        line = file.source.split("\n")[location.line - 1]
        start, end = location.column, location.column + len(old_name)
        if line[start - 1 : end - 1] != old_name or file.provider is not None:
            raise RenameRefused(
                f"{refusal}: its use at {_place(location)} cannot be edited"
            )
        file_edits = edits.setdefault(location.filename, [])
        colon = re.compile(r"\s*:").match(line, end - 1)
        split = location in table.shared_labels and not (
            location in names and location in labels
        )
        if split and colon is None:
            raise RenameRefused(
                f"{refusal}: its use at {_place(location)} cannot be edited"
            )
        if location in labels or not split:
            file_edits.append(Edit(location.line, start, end, new_name))
        if split and colon is not None:
            after = colon.end() + 1
            variable = old_name if location in labels else new_name
            file_edits.append(Edit(location.line, after, after, f" {variable}"))
            moved[location] = after
    return edits, moved


def apply_edits(source: str, edits: Iterable[Edit]) -> str:
    """*source* with *edits*, which do not overlap, applied."""
    lines = source.split("\n")
    for edit in sorted(edits, key=lambda e: (e.line, e.column), reverse=True):
        line = lines[edit.line - 1]
        lines[edit.line - 1] = (
            line[: edit.column - 1] + edit.text + line[edit.end_column - 1 :]
        )
    return "\n".join(lines)


def _reject_changed_bindings(
    before: SymbolTable,
    after: SymbolTable,
    edits: Mapping[str, list[Edit]],
    moved: Mapping[SourceLocation, int],
    refusal: str,
) -> None:
    """Refuse when a name would refer to another definition than it does now."""
    by_line: dict[tuple[str, int], list[Edit]] = {}
    for filename, file_edits in edits.items():
        for edit in file_edits:
            by_line.setdefault((filename, edit.line), []).append(edit)

    def new_place(location: SourceLocation, label: bool) -> SourceLocation:
        line_edits = by_line.get((location.filename, location.line))
        if line_edits is None:
            return location
        column = location.column
        if not label and location in moved:
            column = moved[location]
        shift = sum(
            len(edit.text) - (edit.end_column - edit.column)
            for edit in line_edits
            if edit.column < column
        )
        if not label and location in moved:
            shift += 1  # the space after the colon
        return SourceLocation(location.line, column + shift, location.filename)

    expected = {
        (new_place(place, label), label): {
            (new_place(defn.written_at, False), defn.kind) for defn in definitions
        }
        for (place, label), definitions in _bindings(before).items()
    }
    found = _bindings(after)
    for place, label in sorted(
        expected.keys() | found.keys(), key=lambda key: (key[0].filename, key[0].line)
    ):
        definitions = found.get((place, label), set())
        meant = expected.get((place, label), set())
        for defn in definitions:
            if (defn.written_at, defn.kind) not in meant:
                raise RenameRefused(
                    f"{refusal}: '{defn.name}' at {_place(place)} would then refer "
                    f"to the {defn.kind} declared at {_place(defn.written_at)}"
                )
        # A package's import may declare two names of a module in one place.
        if len({(defn.written_at, defn.kind) for defn in definitions}) != len(meant):
            raise RenameRefused(
                f"{refusal}: the name at {_place(place)} would lose its definition"
            )


def _bindings(
    table: SymbolTable,
) -> dict[tuple[SourceLocation, bool], set[SymbolDef]]:
    """What each name refers to, by where it is and whether it is a label."""
    bindings: dict[tuple[SourceLocation, bool], set[SymbolDef]] = {}
    for defn in table.definitions:
        bindings.setdefault((defn.written_at, False), set()).add(defn)
    for ref in table.references:
        bindings.setdefault((ref.location, ref.label), set()).add(ref.definition)
    return bindings


def _first_line(error: Exception) -> str:
    return str(error).split("\n", 1)[0]


def _place(location: SourceLocation) -> str:
    return f"{Path(location.filename).name}:{location.line}:{location.column}"
