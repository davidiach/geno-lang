"""
DependencyGraph — import graph resolution and validation
=========================================================

Layer 2 of the project resolution pipeline (builds on ProjectGraph):
1. Parse each discovered file to extract ``import`` statements
2. Build a directed graph of module dependencies
3. Validate: detect circular imports and name collisions
4. Produce a topologically sorted module list for compilation
"""

from __future__ import annotations

import hashlib
import heapq
import logging
import os
import pickle
import re
import sys
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Set, Tuple

from . import ast_nodes as _ast_nodes
from . import tokens as _tokens
from . import types as _types
from .ast_nodes import FunctionDef, ImportStatement, Program, TestBlock
from .entrypoint import find_start_function
from .lexer import Lexer, LexerError
from .module_resolver import _STD_DIR
from .parser import Parser
from .parser_base import SYNTAX_ERRORS, ParseError, ParseErrors, raise_syntax_errors
from .project_graph import (
    ProjectGraph,
    ResolvedFile,
    dependency_private_graph_name,
    module_display_name,
    std_private_graph_name,
)
from .source_files import read_source
from .stdin_source import source_label
from .stdlib_scope import STDLIB_DIR

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

_PARSE_CACHE_VERSION = (
    6  # Phase 4: selective/re-exported imports, record destructure, @no_example
)
_CACHE_ROOT_ENV = "GENO_CACHE_DIR"
_DISABLE_CACHE_ENV = "GENO_DISABLE_DEP_GRAPH_CACHE"
_CACHE_PICKLE_PROTOCOL = 3


def _module_defined_classes(module: object) -> set[tuple[str, str]]:
    """Return class globals defined directly in ``module``."""
    module_name = getattr(module, "__name__", None)
    if module_name is None:
        return set()
    return {
        (module_name, name)
        for name, obj in vars(module).items()
        if isinstance(obj, type) and getattr(obj, "__module__", None) == module_name
    }


_SAFE_UNPICKLE_GLOBALS = frozenset(
    {
        ("geno.dependency_graph", "_ParsedModuleCacheEntry"),
    }
    | _module_defined_classes(_ast_nodes)
    | _module_defined_classes(_tokens)
    | _module_defined_classes(_types)
)


class _RestrictedUnpickler(pickle.Unpickler):
    """Unpickler that only allows known-safe project data classes."""

    def find_class(self, module: str, name: str):  # type: ignore[override]
        if (module, name) not in _SAFE_UNPICKLE_GLOBALS:
            raise pickle.UnpicklingError(f"Blocked unpickle of {module}.{name}")
        return super().find_class(module, name)


def _safe_loads(data: bytes):
    """Deserialize bytes with class restrictions."""
    import io as _io

    return _RestrictedUnpickler(_io.BytesIO(data)).load()


def _safe_load(handle):
    """Deserialize from a file handle with class restrictions."""
    return _RestrictedUnpickler(handle).load()


def _compiler_fingerprint() -> str:
    """Hash the parser and AST source files to detect compiler changes."""
    h = hashlib.sha256()
    h.update(str(_PARSE_CACHE_VERSION).encode())
    pkg_dir = Path(__file__).resolve().parent
    for name in (
        "ast_nodes.py",
        "dependency_graph.py",
        "lexer.py",
        "parser.py",
        "parser_base.py",
        "parser_expressions.py",
        "parser_patterns.py",
        "parser_statements.py",
        "parser_types.py",
        "tokens.py",
    ):
        src = pkg_dir / name
        if src.exists():
            h.update(src.read_bytes())
    return h.hexdigest()


_COMPILER_FINGERPRINT: str | None = None
_PARSED_MODULE_CACHES: Dict[str, _ParsedModuleCache] = {}


def _get_compiler_fingerprint() -> str:
    """Return the cached compiler fingerprint (computed once per process)."""
    global _COMPILER_FINGERPRINT
    if _COMPILER_FINGERPRINT is None:
        _COMPILER_FINGERPRINT = _compiler_fingerprint()
    return _COMPILER_FINGERPRINT


def _source_digest(data: bytes) -> str:
    """Return a stable digest for source content cache validation."""
    return hashlib.sha256(data).hexdigest()


class DependencyGraphError(Exception):
    """Error raised during dependency graph resolution."""


class CircularDependencyError(DependencyGraphError):
    """Raised when a circular import is detected."""

    def __init__(self, cycle: List[str]):
        self.cycle = cycle
        cycle_str = " -> ".join(map(module_display_name, cycle))
        super().__init__(f"Circular import detected: {cycle_str}")


class NameCollisionError(DependencyGraphError):
    """Raised when two files define the same module name."""

    def __init__(self, name: str, path_a: Path, path_b: Path):
        self.name = name
        self.path_a = path_a
        self.path_b = path_b
        super().__init__(
            f"Module name collision: '{name}' defined by both {path_a} and {path_b}"
        )


@dataclass
class _ParsedModuleCacheEntry:
    """Serialized parse result for a single Geno source file."""

    cache_version: int
    compiler_fingerprint: str
    source_path: str
    mtime_ns: int
    size: int
    source_hash: str
    program_payload: bytes
    imports: List[str]


class _ParsedModuleCache:
    """Persistent parse cache keyed by file path + metadata."""

    def __init__(self, cache_dir: Path | None):
        self.cache_dir = cache_dir
        self._memory: Dict[str, Tuple[str, int, int, str, bytes, List[str]]] = {}
        # Emit the first on-disk write failure loudly (a read-only/full/wrong-
        # ownership cache dir otherwise silently re-parses every module on every
        # invocation with no signal); throttle the rest to DEBUG.
        self._warned_store_failure = False
        if self.cache_dir is not None:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning(
                    "Disabling on-disk parse cache: cannot create %s: %s",
                    self.cache_dir,
                    exc,
                )
                self.cache_dir = None

    def load_or_parse(self, path: Path, source: str) -> Tuple[Program, List[str]]:
        """Hash and parse the same snapshot that the caller stores in the graph."""
        resolved = path.resolve()
        stat = resolved.stat()
        source_hash = _source_digest(source.encode("utf-8"))
        compiler_fingerprint = _get_compiler_fingerprint()
        key = str(resolved)
        memory_entry = self._memory.get(key)
        if memory_entry is not None:
            (
                cached_fingerprint,
                cached_mtime_ns,
                cached_size,
                cached_source_hash,
                cached_program_payload,
                cached_imports,
            ) = memory_entry
            if (
                cached_fingerprint == compiler_fingerprint
                and cached_mtime_ns == stat.st_mtime_ns
                and cached_size == stat.st_size
                and cached_source_hash == source_hash
            ):
                cached_result = self._deserialize_result(
                    cached_program_payload, cached_imports
                )
                if cached_result is not None:
                    return cached_result
                self._memory.pop(key, None)

        disk_cached = self._load_from_disk(
            resolved, stat.st_mtime_ns, stat.st_size, source_hash
        )
        if disk_cached is not None:
            cached_program_payload, cached_imports = disk_cached
            cached_result = self._deserialize_result(
                cached_program_payload, cached_imports
            )
            if cached_result is not None:
                self._memory[key] = (
                    compiler_fingerprint,
                    stat.st_mtime_ns,
                    stat.st_size,
                    source_hash,
                    cached_program_payload,
                    cached_imports,
                )
                return cached_result

        program, imports = _parse_module_source(source, resolved)
        imports_list = list(imports)
        # Serializing the AST can exceed Python's recursion limit for a valid
        # but very deeply-nested program (e.g. a long left-associative operator
        # chain: `1 + 1 + ... + 1`). The parse already succeeded, so degrade to
        # no-cache for this module rather than crashing the whole command with a
        # raw RecursionError (H-08).
        try:
            program_payload = self._serialize_program(program)
        except (RecursionError, pickle.PickleError) as exc:
            logger.debug(
                "Parse cache: not caching %s (AST not serializable): %s",
                resolved,
                exc,
            )
            return program, imports_list
        self._memory[key] = (
            compiler_fingerprint,
            stat.st_mtime_ns,
            stat.st_size,
            source_hash,
            program_payload,
            imports_list,
        )
        self._store_to_disk(
            resolved,
            stat.st_mtime_ns,
            stat.st_size,
            source_hash,
            program_payload,
            imports_list,
        )
        return program, imports_list

    @staticmethod
    def _serialize_program(program: Program) -> bytes:
        """Serialize a parsed program once for cache reuse."""
        return pickle.dumps(program, protocol=_CACHE_PICKLE_PROTOCOL)

    @staticmethod
    def _deserialize_result(
        program_payload: bytes, imports: List[str]
    ) -> Tuple[Program, List[str]] | None:
        """Return a fresh parse result, or None when the serialized payload is invalid."""
        try:
            program = _safe_loads(program_payload)
        except (
            EOFError,
            ImportError,
            pickle.PickleError,
            AttributeError,
            TypeError,
            ValueError,
        ):
            return None
        return program, list(imports)

    def _cache_path_for(self, source_path: Path) -> Path | None:
        if self.cache_dir is None:
            return None
        digest = hashlib.sha256(str(source_path).encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.pickle"

    def _load_from_disk(
        self, source_path: Path, mtime_ns: int, size: int, source_hash: str
    ) -> Tuple[bytes, List[str]] | None:
        cache_path = self._cache_path_for(source_path)
        if cache_path is None or not cache_path.exists():
            return None

        try:
            with cache_path.open("rb") as handle:
                entry = _safe_load(handle)
        except (
            OSError,
            EOFError,
            ImportError,
            pickle.PickleError,
            AttributeError,
            TypeError,
            ValueError,
        ) as exc:
            # A corrupt/unreadable entry is a legitimate cache miss; record it
            # at DEBUG so a persistently broken cache dir is diagnosable.
            logger.debug(
                "Ignoring unreadable parse-cache entry %s: %s", cache_path, exc
            )
            return None

        if not isinstance(entry, _ParsedModuleCacheEntry):
            return None
        if entry.cache_version != _PARSE_CACHE_VERSION:
            return None
        if getattr(entry, "compiler_fingerprint", None) != _get_compiler_fingerprint():
            return None
        if entry.source_path != str(source_path):
            return None
        if entry.mtime_ns != mtime_ns or entry.size != size:
            return None
        if getattr(entry, "source_hash", None) != source_hash:
            return None
        if not isinstance(entry.program_payload, bytes):
            return None

        return entry.program_payload, list(entry.imports)

    def _store_to_disk(
        self,
        source_path: Path,
        mtime_ns: int,
        size: int,
        source_hash: str,
        program_payload: bytes,
        imports: List[str],
    ) -> None:
        cache_path = self._cache_path_for(source_path)
        if cache_path is None:
            return

        entry = _ParsedModuleCacheEntry(
            cache_version=_PARSE_CACHE_VERSION,
            compiler_fingerprint=_get_compiler_fingerprint(),
            source_path=str(source_path),
            mtime_ns=mtime_ns,
            size=size,
            source_hash=source_hash,
            program_payload=program_payload,
            imports=list(imports),
        )
        temp_path = cache_path.with_suffix(".tmp")

        try:
            with temp_path.open("wb") as handle:
                pickle.dump(
                    entry,
                    handle,
                    protocol=_CACHE_PICKLE_PROTOCOL,
                )
            temp_path.replace(cache_path)
        except (OSError, pickle.PickleError, AttributeError, TypeError) as exc:
            # Never let a cache-write failure break the user's command, but do
            # not fail silently either: surface the first failure per process at
            # WARNING (throttle the rest to DEBUG). A pickling TypeError/
            # AttributeError signals a real serialization regression rather than
            # an environmental problem, so log those at ERROR.
            if isinstance(exc, (TypeError, AttributeError)):
                logger.error(
                    "Parse cache: failed to serialize %s (likely a bug): %s",
                    source_path,
                    exc,
                    exc_info=True,
                )
            elif not self._warned_store_failure:
                self._warned_store_failure = True
                logger.warning(
                    "Parse cache: failed to write %s: %s "
                    "(further failures logged at DEBUG)",
                    cache_path,
                    exc,
                )
            else:
                logger.debug("Parse cache: failed to write %s: %s", cache_path, exc)
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


@dataclass
class DependencyGraph:
    """Resolved dependency graph with topological ordering."""

    project: ProjectGraph
    # module_name -> list of imported module names
    edges: Dict[str, List[str]] = field(default_factory=dict)
    # module_name -> parsed AST program
    parsed: Dict[str, Program] = field(default_factory=dict)
    # module_name -> ResolvedFile
    file_map: Dict[str, ResolvedFile] = field(default_factory=dict)
    # module_name -> normalized source text used by reparsing surfaces
    normalized_sources: Dict[str, str] = field(default_factory=dict)
    # module_name -> pre-rewrite source text as the caller supplied it
    original_sources: Dict[str, str] = field(default_factory=dict)
    # Topologically sorted module names (dependencies first)
    sorted_modules: List[str] = field(default_factory=list)
    # Whether the modules are those that one file imports, not a project's list
    from_file: bool = False

    @cached_property
    def entry_module(self) -> str | None:
        """The module that a project selects to run, bundle or compile.

        The manifest's ``entrypoint``; else the only module of the project
        itself that defines ``main`` or, if it may target the browser, an app;
        else ``Main``, unless only others define one. None when the project has
        none of them. A ``main`` or ``init`` with parameters in a module that
        another one of the project imports is an ordinary function (spec 4.1.1).
        So is the only one, outside ``Main``, when a module other than a test
        module imports it: the project is a library."""
        if self.project.entrypoint:
            return self.project.entrypoint
        own_modules = self._start_functions
        candidates = [name for name, start in own_modules.items() if start]
        library_parts = {
            name
            for importer, resolved_file in self.file_map.items()
            if _is_application_file(resolved_file)
            and not _is_test_module(self.parsed[importer])
            for name in self.edges[importer]
        }
        if len(candidates) == 1 and candidates[0] not in library_parts:
            return candidates[0]
        return "Main" if "Main" in (candidates or own_modules) else None

    @cached_property
    def _start_functions(self) -> dict[str, FunctionDef | None]:
        """What a host calls first in each module of the project it may start.

        They are all its own modules but those whose ``main`` or ``init`` is an
        ordinary function: it has parameters and another module imports it."""
        targets = self.project.targets
        browser = not targets or "browser" in targets
        starts = {
            name: find_start_function(self.parsed[name], browser=browser)
            for name, resolved_file in self.file_map.items()
            if _is_application_file(resolved_file)
        }
        imported = {name for importer in starts for name in self.edges[importer]}
        return {
            name: start
            for name, start in starts.items()
            if not (start and start.params and name in imported)
        }

    @cached_property
    def dependencies(self) -> frozenset[str]:
        """The modules of installed packages and of the standard library."""
        return dependency_modules(self.file_map)

    @cached_property
    def start_module(self) -> str:
        """The module that commands run or compile, also when none is selected.

        It is ``entry_module``; else the last one of the project itself in
        dependency order. A package's ``main`` is never the entrypoint."""
        if self.entry_module is not None:
            return self.entry_module
        own_modules = [
            name
            for name in self.sorted_modules
            if name in self.file_map and _is_application_file(self.file_map[name])
        ]
        return (own_modules or self.sorted_modules)[-1]

    def start_notice(self, picked: str, manifest: str = "geno.toml") -> str | None:
        """The warning for a project that proposal 0032 will treat differently.

        *picked* is the module that the command starts now, and *manifest* the
        name of the file it reads. A later release starts the only module that
        can, or stops when several can and none is ``Main``. A project in which
        none can is a library, and stays as is."""
        starts = [
            name
            for name, start in self._start_functions.items()
            if start and not start.params
        ]
        if self.project.entrypoint or not starts:
            return None
        if "Main" in starts or starts == [picked]:
            return None
        notice = f"No `entrypoint` is set, so Geno picked {picked}"
        # `entrypoint` takes a PascalCase name, as an import does.
        named = [name for name in starts if name[0].isupper()]
        if not named:
            advice = (
                "Pass the file to start, or give it a PascalCase name and set "
                f"`entrypoint` in {manifest}."
            )
        elif len(starts) == 1:
            advice = f"Set `entrypoint` in {manifest} to choose."
        else:
            example = picked if picked in named else named[0]
            advice = (
                f'Choose one in {manifest}, for example `entrypoint = "{example}"`.'
            )
        if len(starts) == 1:
            return (
                f"{notice}; a later release will pick {starts[0]}, the only module "
                f"that can start. {advice}"
            )
        names = starts if len(starts) < 5 else [*starts[:3], f"{len(starts) - 3} more"]
        return (
            f"{notice}, but {', '.join(names[:-1])} and {names[-1]} can start; a later "
            f"release will stop and ask. {advice}"
        )

    @classmethod
    def resolve(
        cls,
        project: ProjectGraph,
        source_overrides: Mapping[Path, str] | None = None,
        *,
        _preparsed: Mapping[Path, tuple[str, Program]] | None = None,
    ) -> DependencyGraph:
        """Build and validate the dependency graph from a ProjectGraph.

        Parses all files, extracts imports, detects cycles and name
        collisions, and returns a topologically sorted module order.
        """
        graph = cls(project=project)
        parse_cache = _get_parsed_module_cache()
        overrides = {
            Path(path).resolve(): source
            for path, source in (source_overrides or {}).items()
        }
        dependency_package_modules = _dependency_package_module_maps(
            project, [path.stem for path in overrides if not path.is_file()]
        )

        # Step 1: Build file_map and check for name collisions
        for resolved_file in project.files:
            name = resolved_file.graph_key
            if name in graph.file_map:
                raise NameCollisionError(
                    name, graph.file_map[name].path, resolved_file.path
                )
            graph.file_map[name] = resolved_file

        # Step 2: Parse each file and extract imports
        broken: list[LexerError | ParseError | ParseErrors] = []
        for name, resolved_file in graph.file_map.items():
            resolved_path = resolved_file.path.resolve()
            override_source = overrides.get(resolved_path)
            if override_source is None:
                source_text = read_source(resolved_path)
                # A save can land between import discovery and graph expansion.
                # Reuse the AST only when it describes the source we just read.
                previous = _preparsed.get(resolved_path) if _preparsed else None
            else:
                source_text, previous = override_source, None
            try:
                if previous is not None and previous[0] == source_text:
                    program = previous[1]
                elif override_source is None:
                    program, _ = parse_cache.load_or_parse(resolved_path, source_text)
                else:
                    program, _ = _parse_module_source(source_text, resolved_file.path)
            except SYNTAX_ERRORS as error:
                broken.append(error)
                continue
            graph.original_sources[name] = source_text
            if resolved_file.is_dependency and resolved_file.package_name is not None:
                program, imports, source_text = _rewrite_dependency_imports(
                    program,
                    source_text,
                    dependency_package_modules.get(resolved_file.package_name, {}),
                )
            elif project.import_aliases:
                program, imports, source_text = _rewrite_dependency_imports(
                    program, source_text, project.import_aliases
                )
            else:
                imports = _extract_imports(program)
            graph.parsed[name] = program
            graph.edges[name] = imports
            graph.normalized_sources[name] = source_text

        raise_syntax_errors(broken)

        # Step 2b: Auto-resolve standard library imports
        _resolve_std_imports(graph, parse_cache, overrides)

        # Step 3: Detect circular imports via DFS
        _detect_cycles(graph.edges)

        # Step 4: Topological sort (dependencies first)
        graph.sorted_modules = _topological_sort(graph.edges)

        return graph


def _is_test_module(program: Program) -> bool:
    """Whether the module has tests and offers importers nothing by ``export``.

    A module with neither may be a library: it exposes all that it defines."""
    return any(isinstance(defn, TestBlock) for defn in program.definitions) and not any(
        getattr(defn, "exported", False) for defn in program.definitions
    )


def _is_application_file(resolved_file: ResolvedFile) -> bool:
    """Whether the file belongs to neither a package nor the standard library."""
    return (
        not resolved_file.is_dependency
        and resolved_file.path.parent.resolve() != STDLIB_DIR
    )


def dependency_modules(file_map: Mapping[str, ResolvedFile]) -> frozenset[str]:
    """The modules in *file_map* of packages and of the standard library."""
    return frozenset(
        name
        for name, resolved_file in file_map.items()
        if not _is_application_file(resolved_file)
    )


def _dependency_package_module_maps(
    project: ProjectGraph, in_memory_modules: Iterable[str] = ()
) -> Dict[str, Dict[str, str]]:
    """Map the names each installed package can import to graph keys.

    In order: the package's own modules, the packages its manifest declares,
    the standard library, then the other installed packages. An application's
    module never satisfies the import: its name maps to a key no file has.
    ``in_memory_modules`` names those that no file backs.
    """
    own: Dict[str, List[ResolvedFile]] = {}
    for resolved_file in project.files:
        if resolved_file.is_dependency and resolved_file.package_name is not None:
            own.setdefault(resolved_file.package_name, []).append(resolved_file)
    if not own:
        return {}
    application = project.application_modules.union(
        in_memory_modules,
        (
            resolved_file.module_name
            for resolved_file in project.files
            if _is_application_file(resolved_file)
        ),
    )
    entries = [
        entry for files in own.values() for entry in files if entry.graph_name is None
    ]
    indirect = [
        entry
        for package, files in own.items()
        for entry in files
        if entry.graph_name is not None
        and entry.graph_name == project.indirect_entries.get(package)
    ]
    taken = set(application).union(entry.module_name for entry in entries)
    # The import walk of one file saw every module of the project.
    taken.update(
        module_display_name(resolved_file.graph_name)
        for resolved_file in project.files
        if not resolved_file.is_dependency and resolved_file.graph_name is not None
    )
    std_modules = {
        path.stem: std_private_graph_name(path.stem)
        if path.stem in taken
        else path.stem
        for path in STDLIB_DIR.glob("*.geno")
    }
    package_modules: Dict[str, Dict[str, str]] = {}
    for package, files in own.items():
        declared = project.package_dependencies.get(package, [])
        modules = {
            name: dependency_private_graph_name(package, name) for name in application
        }
        modules.update(project.import_aliases)
        modules.update(
            (entry.module_name, entry.graph_key) for entry in [*indirect, *entries]
        )
        modules.update(std_modules)
        modules.update(
            (entry.module_name, entry.graph_key)
            for entry in [*indirect, *entries]
            if entry.package_name in declared
        )
        for resolved_file in files:
            modules[resolved_file.module_name] = resolved_file.graph_key
            modules[resolved_file.path.stem] = resolved_file.graph_key
        package_modules[package] = modules
    return package_modules


# `import` and whatever the lexer skips before the module name.
_IMPORT_PREFIX_RE = re.compile(r"import(?:[ \t\r\n]+|//[^\n]*|/\*.*?\*/)*", re.DOTALL)


def _splice_import_names(
    source: str, edits: List[Tuple[_tokens.SourceLocation, str, str]]
) -> str:
    """Replace the module name of each import, given as (location, old, new)."""
    line_starts = [0]
    for line in source.split("\n"):
        line_starts.append(line_starts[-1] + len(line) + 1)
    pieces: List[str] = []
    copied = 0
    for location, old, new in edits:
        start = line_starts[location.line - 1] + location.column - 1
        prefix = _IMPORT_PREFIX_RE.match(source, start)
        assert prefix is not None, f"no import at {location}"
        pieces += [source[copied : prefix.end()], new]
        copied = prefix.end() + len(old)
    return "".join(pieces) + source[copied:]


def _rewrite_dependency_imports(
    program: Program,
    source_text: str,
    package_modules: Mapping[str, str],
) -> Tuple[Program, List[str], str]:
    """Rewrite a module's imports to the graph keys *package_modules* gives."""
    edits: List[Tuple[_tokens.SourceLocation, str, str]] = []
    imports: List[str] = []
    definitions: List[_ast_nodes.Definition] = []

    for defn in program.definitions:
        definitions.append(defn)
        if not isinstance(defn, ImportStatement):
            continue
        rewritten_name = package_modules.get(defn.module_name, defn.module_name)
        if rewritten_name != defn.module_name:
            source_name = rewritten_name
            if defn.alias is None and defn.items is None:
                # An unaliased import provides both unqualified exports and its
                # original namespace. An explicit alias alone would hide the
                # unqualified exports, so retain both import shapes.
                namespace = ImportStatement(
                    location=defn.location,
                    module_name=rewritten_name,
                    alias=defn.module_name,
                )
                namespace._name_location = defn._name_location
                namespace._alias_location = defn._name_location
                namespace._source_name = defn.module_name
                definitions.append(namespace)
                source_name += f" import {rewritten_name} as {defn.module_name}"
            edits.append((defn.location, defn.module_name, source_name))
            defn._source_name = defn.module_name
            defn.module_name = rewritten_name
        imports.append(defn.module_name)

    program.definitions = definitions
    if edits:
        source_text = _splice_import_names(source_text, edits)
    return program, imports, source_text


def _resolve_std_imports(
    graph: DependencyGraph,
    parse_cache: _ParsedModuleCache,
    source_overrides: Mapping[Path, str] | None = None,
) -> None:
    """Auto-add standard library modules referenced by imports."""
    overrides = {
        Path(path).resolve(): source
        for path, source in (source_overrides or {}).items()
    }
    seen: Set[str] = set(graph.file_map)
    pending: list[str] = []

    def enqueue(imports: List[str]) -> None:
        for name in imports:
            if name not in seen:
                seen.add(name)
                heapq.heappush(pending, name)

    for imports in graph.edges.values():
        enqueue(imports)

    while pending:
        name = heapq.heappop(pending)
        module_name = module_display_name(name)
        if name not in {module_name, std_private_graph_name(module_name)}:
            continue  # a package's import that nothing satisfies
        std_path = _STD_DIR / f"{module_name}.geno"
        # Unlike Path.is_file, this is False for a name the file system rejects.
        if not os.path.isfile(std_path):
            continue
        resolved = ResolvedFile(
            module_name=module_name,
            path=std_path,
            graph_name=name if name != module_name else None,
        )
        graph.file_map[name] = resolved

        override_source = overrides.get(std_path.resolve())
        if override_source is None:
            source_text = read_source(std_path)
            program, mod_imports = parse_cache.load_or_parse(std_path, source_text)
        else:
            source_text = override_source
            program, mod_imports = _parse_module_source(override_source, std_path)
        graph.parsed[name] = program
        graph.edges[name] = mod_imports
        graph.normalized_sources[name] = source_text
        graph.original_sources[name] = source_text
        enqueue(mod_imports)


def _parse_module_source(source: str, path: Path) -> Tuple[Program, List[str]]:
    """Parse Geno source text and extract its direct imports."""
    tokens = Lexer(source, source_label(path)).tokenize()
    program = Parser(tokens, source).parse_program()
    return program, _extract_imports(program)


def _extract_imports(program: Program) -> List[str]:
    """Collect import names from a parsed program."""
    imports: List[str] = []
    for defn in program.definitions:
        if isinstance(defn, ImportStatement):
            imports.append(defn.module_name)
    return imports


def _dependency_cache_dir() -> Path | None:
    """Return the on-disk dependency-graph cache directory, if enabled."""
    if os.environ.get(_DISABLE_CACHE_ENV) == "1":
        return None

    override = os.environ.get(_CACHE_ROOT_ENV)
    if override:
        return Path(override).expanduser().resolve() / (
            f"dependency-graph-v{_PARSE_CACHE_VERSION}"
        )

    return _default_cache_root() / f"dependency-graph-v{_PARSE_CACHE_VERSION}"


def _get_parsed_module_cache() -> _ParsedModuleCache:
    """Return the process-local parsed-module cache for the active cache dir."""
    cache_dir = _dependency_cache_dir()
    if cache_dir is None:
        return _ParsedModuleCache(None)

    key = str(cache_dir)
    cache = _PARSED_MODULE_CACHES.get(key)
    if cache is None:
        cache = _ParsedModuleCache(cache_dir)
        _PARSED_MODULE_CACHES[key] = cache
    return cache


def _default_cache_root() -> Path:
    """Choose a platform-appropriate user cache directory."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "geno"

    local_app_data = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local_app_data:
        return Path(local_app_data) / "geno"

    return Path.home() / ".cache" / "geno"


def _detect_cycles(edges: Dict[str, List[str]]) -> None:
    """Detect circular imports using iterative DFS.

    Only considers edges where both endpoints are known modules
    (external/unresolved imports are ignored for cycle detection).
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color: Dict[str, int] = dict.fromkeys(edges, WHITE)
    # Filter each adjacency list once. Rebuilding it for every suspended DFS
    # frame makes a node with d imports cost O(d**2) instead of O(d).
    adjacency = {
        name: [neighbor for neighbor in imports if neighbor in edges]
        for name, imports in edges.items()
    }

    for start in edges:
        if color[start] != WHITE:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        while stack:
            node, idx = stack.pop()
            if idx == 0:
                color[node] = GRAY

            neighbors = adjacency[node]
            if idx < len(neighbors):
                stack.append((node, idx + 1))
                neighbor = neighbors[idx]
                if color[neighbor] == GRAY:
                    # Reconstruct the cycle
                    cycle = [neighbor]
                    for frame_node, _ in reversed(stack):
                        cycle.append(frame_node)
                        if frame_node == neighbor:
                            break
                    cycle.reverse()
                    raise CircularDependencyError(cycle)
                if color[neighbor] == WHITE:
                    stack.append((neighbor, 0))
            else:
                color[node] = BLACK


def _topological_sort(edges: Dict[str, List[str]]) -> List[str]:
    """Return modules in topological order (dependencies first).

    If A imports B, B appears before A in the output.
    Ignores edges to modules not in the graph (external imports).
    """
    # Build reverse adjacency: for each module, who depends on it?
    dependents: Dict[str, List[str]] = {name: [] for name in edges}
    # in_degree[X] = how many modules X depends on (within the graph)
    in_degree: Dict[str, int] = dict.fromkeys(edges, 0)
    for name, imports in edges.items():
        for imp in imports:
            if imp in dependents:
                dependents[imp].append(name)
                in_degree[name] += 1

    # Start with modules that have no in-graph dependencies
    queue: list[str] = sorted([name for name, deg in in_degree.items() if deg == 0])
    heapq.heapify(queue)
    result: List[str] = []

    while queue:
        node = heapq.heappop(queue)
        result.append(node)
        for dependent in dependents.get(node, []):
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                heapq.heappush(queue, dependent)

    return result
