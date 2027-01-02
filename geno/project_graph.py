"""
ProjectGraph — file discovery and manifest parsing
====================================================

Layer 1 of the project resolution pipeline:
1. Find the project root by walking up to ``geno.toml``
2. Parse the manifest to get files, entrypoint, and dependencies
3. Resolve all ``.geno`` file paths relative to the project root
4. Resolve package dependency paths from ``geno_modules/``

Produces a flat list of resolved file paths — no graph analysis yet.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Dict, FrozenSet, List

from .workspace_boundary import project_ancestors

if TYPE_CHECKING:
    from .manifest import Dependency, Manifest

_logger = logging.getLogger(__name__)


class ProjectGraphError(Exception):
    """Error raised during project discovery or resolution."""


class ProjectResolutionError(Exception):
    """Raised when a path cannot be resolved to an executable Geno project."""


def _resolve_contained_path(path: Path, root: Path) -> Path | None:
    """Return the resolved path when it stays within *root*, else None."""
    resolved = path.resolve()
    if resolved.is_relative_to(root.resolve()):
        return resolved
    return None


def _validated_module_name(name: str, *, source: str) -> str:
    """Return an identifier-safe module name or raise a graph error."""
    from .manifest import validate_module_name

    try:
        validate_module_name(name)
    except ValueError as exc:
        raise ProjectGraphError(f"{exc} (from {source})") from exc
    return name


def _source_files_in(directory: Path) -> List[Path]:
    """The ``.geno`` files of *directory*; a folder may end in ``.geno`` too.

    A dangling link is kept, so that it is reported and not passed over."""
    return sorted(path for path in directory.glob("*.geno") if not path.is_dir())


def _file_entry_to_path(root: Path, file_name: str) -> Path:
    """Resolve a manifest file entry to its candidate ``.geno`` path."""
    if not file_name.endswith(".geno"):
        file_name = file_name + ".geno"
    return root / file_name


@dataclass
class ResolvedFile:
    """A resolved .geno file path with its module name."""

    module_name: str
    path: Path
    is_dependency: bool = False
    package_name: str | None = None  # Set for dependency files
    graph_name: str | None = None  # Internal unique graph key when needed
    example_policy: str | None = None  # A dependency's own [checks] examples

    @property
    def graph_key(self) -> str:
        """Return the unique module key used by downstream graph resolution."""
        return self.graph_name or self.module_name


def _encode_graph_name_part(value: str) -> str:
    """Return an identifier-safe, collision-free graph-name component."""
    if not value:
        return "Empty"
    return "_".join(f"{ord(ch):02X}" for ch in value)


def dependency_private_graph_name(package_name: str, module_name: str) -> str:
    """Build a unique internal graph key for a dependency-private module."""
    safe_package = _encode_graph_name_part(package_name)
    safe_module = _encode_graph_name_part(module_name)
    return f"GenoDep{safe_package}__{safe_module}"


def std_private_graph_name(module_name: str) -> str:
    """Build the graph key of a standard-library module only packages import.

    It is needed when the application or a package defines a module of the same
    name, which holds the plain key. No package has an empty name."""
    return dependency_private_graph_name("", module_name)


_PRIVATE_GRAPH_NAME_RE = re.compile(
    r"GenoDep(Empty|[0-9A-F]{2}(?:_[0-9A-F]{2})*)__([0-9A-F]{2}(?:_[0-9A-F]{2})*)"
)


def _split_graph_name(graph_key: str) -> tuple[str | None, str]:
    """Return the package, if the key names one, and the module of *graph_key*."""
    match = _PRIVATE_GRAPH_NAME_RE.fullmatch(graph_key)
    if match is None:
        return None, graph_key
    package, module = (
        "std"
        if part == "Empty"
        else "".join(chr(int(code, 16)) for code in part.split("_"))
        for part in match.groups()
    )
    return package, module


def module_display_name(graph_key: str) -> str:
    """Return the name an ``import`` uses for the module with *graph_key*."""
    return _split_graph_name(graph_key)[1]


def module_source_label(graph_key: str) -> str:
    """Name the module with *graph_key* apart from every other of the program.

    Reports use it where only a file name tells two modules apart."""
    package, module = _split_graph_name(graph_key)
    return module if package is None else f"{package}/{module}"


def describe_module(graph_key: str) -> str:
    """Name the module with *graph_key* for a message, with its package if private."""
    package, module = _split_graph_name(graph_key)
    return f"module '{module}'" + (f" of package '{package}'" if package else "")


def _has_list_without(manifest_path: Path, module_file: Path) -> bool:
    """Whether *manifest_path* has a ``files`` list that lacks *module_file*."""
    from .manifest import parse_manifest

    files = parse_manifest(manifest_path).files
    listed = {
        _file_entry_to_path(manifest_path.parent, name).resolve() for name in files
    }
    return bool(listed) and module_file.resolve() not in listed


def explain_missing_package(module: str, importer: Path) -> str | None:
    """Say which package would give *importer* the module, if one of them would.

    A package can need one that is not installed, and an application can import
    only the packages that its own geno.toml declares."""
    from .manifest import (
        can_map_to_pascal,
        kebab_to_pascal,
        package_import_name,
        parse_manifest,
    )
    from .module_resolver import _dependency_package_for_path
    from .package_manager import find_package_owner_root

    root = find_package_owner_root(importer)
    if root is None:
        return None
    modules_dir = root / "geno_modules"

    def declared_by(package: str) -> List[Dependency]:
        manifest = _parse_dependency_manifest(modules_dir / package)
        return list(manifest.dependencies.values()) if manifest is not None else []

    package = _dependency_package_for_path(importer, root)
    if package is not None:
        missing = [
            dep for dep in declared_by(package) if not (modules_dir / dep.name).is_dir()
        ]
        # The entry module of a name like `my_lib` is known only once installed.
        for dep in sorted(missing, key=lambda dep: not can_map_to_pascal(dep.name)):
            if package_import_name(dep.name, module) == module:
                return (
                    f"Package '{package}' needs the package '{dep.name}' "
                    f"({dep.git}), which is not installed. Run 'geno install'"
                )
        return None

    declared = parse_manifest(root / "geno.toml").dependencies
    asking = [name for name in declared if (modules_dir / name).is_dir()]
    for name in asking:
        for dep in declared_by(name):
            dep_dir = modules_dir / dep.name
            if dep.name in asking or not dep_dir.is_dir():
                continue
            asking.append(dep.name)
            entry = _resolve_dependency_entry(
                dep_dir,
                dep.name,
                kebab_to_pascal(dep.name),
                dep_manifest=_parse_dependency_manifest(dep_dir),
            )
            if entry and package_import_name(dep.name, entry.stem) == module:
                ref = f" --tag {dep.tag}" if dep.tag else ""
                if not dep.tag and dep.branch != "main":
                    ref = f" --branch {dep.branch}"
                return (
                    f"The package '{dep.name}' has it, but only the package '{name}' "
                    f"declares that. Run 'geno add {dep.name} {dep.git}{ref}' to "
                    "import it here"
                )
    return None


def explain_unknown_module(
    message: str,
    importer: str,
    *,
    manifest_path: Path | None = None,
    from_file: bool = False,
) -> str:
    """Add to an "Unknown module" *message* why a project lacks the module.

    A program run by its file finds a module next to it, in any letter case. A
    project has the files its manifest lists, or else all of its directory,
    under their exact names. *importer* is the file with the import, and
    *manifest_path* the manifest of its project if that is not its geno.toml.
    *from_file* tells that the imports were looked up from one file."""
    unknown = re.fullmatch(r"Unknown module: '(\w+)'", message)
    if unknown is None or not Path(importer).is_file():
        return message
    wanted = f"{unknown[1]}.geno"
    if from_file:
        directory = Path(importer).resolve().parent
        return (
            f"Module '{unknown[1]}' not found. Searched for '{wanted}' in {directory}"
        )
    siblings = [
        path.name
        for path in _source_files_in(Path(importer).parent)
        if path.name.lower() == wanted.lower()
    ]
    if wanted in siblings:
        if manifest_path is None:
            root = _find_project_root(Path(importer))
            manifest_path = root / "geno.toml" if root is not None else None
        if manifest_path is not None and _has_list_without(
            manifest_path, Path(importer).with_name(wanted)
        ):
            return f"{message}. `files` in {manifest_path.name} does not list {wanted}"
        return message
    if siblings:
        return f"{message}. The file {siblings[0]} must be named {wanted}"
    explanation = explain_missing_package(unknown[1], Path(importer))
    return f"{message}. {explanation}" if explanation else message


@dataclass(frozen=True)
class SkippedFiles:
    """The ``.geno`` files in a project's folders that the project leaves out."""

    paths: tuple[Path, ...] = ()
    has_manifest: bool = False
    has_files_list: bool = False

    def notice(self, action: str) -> str:
        """Why the files were not *action*, such as "checked", and how to add them.

        The caller names the files below this line."""
        count = len(self.paths)
        files, were, them = (
            (f"{count} .geno file", "was", "it")
            if count == 1
            else (f"{count} .geno files", "were", "them")
        )
        if self.has_files_list:
            return (
                f"{files} {were} not {action}, because `files` in geno.toml does "
                f"not list {them}. Add {them} to `files`:"
            )
        folder = "a sub-folder" if count == 1 else "sub-folders"
        reason = (
            ", because geno.toml has no `files` list and so covers only the files "
            "next to it. To add a sub-folder, list every module in `files`"
            if self.has_manifest
            else ""
        )
        return f"{files} in {folder} {were} not {action}{reason}:"


# Folders whose files are not the project's own source: installed packages and
# Python environments, which hold Geno's standard library.
_FOREIGN_FOLDERS = frozenset({"geno_modules", "node_modules", "site-packages"})


def _own_files_below(root: Path) -> List[Path]:
    """The ``.geno`` files in and below *root*, without those of other projects.

    Hidden folders, installed packages and folders with a geno.toml of their
    own are left out."""
    found: List[Path] = []
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(
            name
            for name in folders
            if not name.startswith(".")
            and name not in _FOREIGN_FOLDERS
            and not os.path.exists(os.path.join(folder, name, "geno.toml"))
        )
        found.extend(Path(folder, n) for n in sorted(names) if n.endswith(".geno"))
    return found


@dataclass
class ProjectGraph:
    """Result of project file discovery."""

    root: Path | None
    entrypoint: str | None
    files: List[ResolvedFile]
    dependencies: Dict[str, Path]  # dep_name -> dep_dir
    example_policy: str = "all"
    # dep_name -> the packages its own manifest declares
    package_dependencies: Dict[str, List[str]] = field(default_factory=dict)
    # Packages that only other packages declare -> the graph key of their entry
    # module. The application cannot import it: no plain name belongs to it.
    indirect_entries: Dict[str, str] = field(default_factory=dict)
    # Every module the application defines, also when ``files`` is narrowed
    application_modules: FrozenSet[str] = frozenset()
    # Old import name of a package (old_package_import_name) -> its import name
    import_aliases: Dict[str, str] = field(default_factory=dict)
    # The targets that geno.toml declares, as it writes them
    targets: List[str] = field(default_factory=list)
    has_manifest: bool = False
    has_files_list: bool = False

    @property
    def file_paths(self) -> List[Path]:
        """All resolved file paths."""
        return [f.path for f in self.files]

    @property
    def module_names(self) -> List[str]:
        """All resolved module names."""
        return [f.module_name for f in self.files]

    def skipped_files(self) -> SkippedFiles:
        """The ``.geno`` files below the root that are not part of the project."""
        if self.root is None:
            return SkippedFiles()
        covered = {file.path for file in self.files}
        return SkippedFiles(
            tuple(
                path
                for path in _own_files_below(self.root)
                if path.resolve() not in covered
            ),
            has_manifest=self.has_manifest,
            has_files_list=self.has_files_list,
        )

    @classmethod
    def discover(
        cls, start_path: Path, *, manifest_path: Path | None = None
    ) -> ProjectGraph:
        """Discover a project starting from a file or directory path.

        If start_path points to a single .geno file without a geno.toml
        in any parent directory, returns a single-file project graph.

        If a geno.toml is found, parses it and resolves all declared files
        and dependencies. An explicit ``manifest_path`` uses that manifest and
        its containing directory instead of searching parents.
        """
        start_path = start_path.resolve()

        # Find project root
        root = (
            manifest_path.resolve().parent
            if manifest_path is not None
            else _find_project_root(start_path)
        )

        if root is None:
            # Single-file fallback
            if start_path.is_file() and start_path.suffix == ".geno":
                module_name = _validated_module_name(
                    start_path.stem, source=str(start_path)
                )
                return cls(
                    root=None,
                    entrypoint=module_name,
                    files=[ResolvedFile(module_name=module_name, path=start_path)],
                    dependencies={},
                )
            if start_path.is_dir():
                # Look for .geno files in the directory
                geno_files = _source_files_in(start_path)
                if geno_files:
                    files = []
                    for geno_file in geno_files:
                        resolved = _resolve_contained_path(geno_file, start_path)
                        if resolved is None:
                            raise ProjectGraphError(
                                f"File '{geno_file.name}' escapes the project root"
                            )
                        files.append(
                            ResolvedFile(
                                module_name=_validated_module_name(
                                    geno_file.stem, source=str(geno_file)
                                ),
                                path=resolved,
                            )
                        )
                    return cls(
                        root=start_path,
                        entrypoint=None,
                        files=files,
                        dependencies={},
                    )
            return cls(
                root=None,
                entrypoint=None,
                files=[],
                dependencies={},
            )

        # Parse manifest
        from .manifest import (
            kebab_to_pascal,
            old_package_import_name,
            package_import_name,
            parse_manifest,
        )

        manifest_path = manifest_path or root / "geno.toml"
        manifest = parse_manifest(manifest_path)

        # Resolve project files
        resolved_files: List[ResolvedFile] = []

        if manifest.files:
            # Explicit file list in manifest
            for file_name in manifest.files:
                file_path = _file_entry_to_path(root, file_name)
                resolved = _resolve_contained_path(file_path, root)
                if resolved is None:
                    raise ProjectGraphError(
                        f"File '{file_name}' escapes the project root"
                    )
                if not file_path.is_file():
                    raise ProjectGraphError(
                        f"File '{file_name}' declared in geno.toml not found "
                        f"at {file_path}"
                    )
                module_name = _validated_module_name(
                    Path(file_name).stem, source=f"geno.toml file '{file_name}'"
                )
                resolved_files.append(
                    ResolvedFile(module_name=module_name, path=resolved)
                )
        else:
            # No explicit files: discover all .geno files in root
            for geno_file in _source_files_in(root):
                resolved = _resolve_contained_path(geno_file, root)
                if resolved is None:
                    raise ProjectGraphError(
                        f"File '{geno_file.name}' escapes the project root"
                    )
                resolved_files.append(
                    ResolvedFile(
                        module_name=_validated_module_name(
                            geno_file.stem, source=str(geno_file)
                        ),
                        path=resolved,
                    )
                )

        # Resolve dependencies from geno_modules/
        resolved_deps: Dict[str, Path] = {}
        package_dependencies: Dict[str, List[str]] = {}
        indirect_entries: Dict[str, str] = {}
        import_aliases: Dict[str, str] = {}
        geno_modules_dir = root / "geno_modules"
        if geno_modules_dir.is_symlink():
            raise ProjectGraphError(
                f"Dependency directory must not be a symbolic link: {geno_modules_dir}"
            )
        geno_modules_root = geno_modules_dir.resolve()

        # Grows by the packages that each package declares in turn.
        needed = list(manifest.dependencies)
        for dep_name in needed:
            dep_dir = geno_modules_dir / dep_name
            if not dep_dir.is_dir():
                if dep_name not in manifest.dependencies:
                    continue  # An import that needs it is what reports it.
                raise ProjectGraphError(
                    f"Dependency '{dep_name}' not found at {dep_dir}. "
                    f"Run 'geno install' to install dependencies."
                )
            resolved_dep_dir = _resolve_contained_path(dep_dir, geno_modules_root)
            if resolved_dep_dir is None:
                raise ProjectGraphError(f"Dependency '{dep_name}' escapes geno_modules")
            resolved_deps[dep_name] = resolved_dep_dir

            # Resolve the dependency's entry file and sibling modules
            pascal_name = kebab_to_pascal(dep_name)
            dep_manifest = _parse_dependency_manifest(resolved_dep_dir)
            dep_entry = _resolve_dependency_entry(
                resolved_dep_dir, dep_name, pascal_name, dep_manifest=dep_manifest
            )
            registered_stems: set[str] = set()
            registered_paths: set[Path] = set()
            if dep_entry is not None:
                entry_name = old_package_import_name(dep_name, dep_entry.stem)
                entry_key = None
                if dep_name not in manifest.dependencies:
                    entry_name = _validated_module_name(
                        package_import_name(dep_name, dep_entry.stem),
                        source=str(dep_entry),
                    )
                    entry_key = dependency_private_graph_name(dep_name, entry_name)
                    indirect_entries[dep_name] = entry_key
                resolved_files.append(
                    ResolvedFile(
                        module_name=entry_name,
                        path=dep_entry,
                        is_dependency=True,
                        package_name=dep_name,
                        graph_name=entry_key,
                    )
                )
                registered_stems.add(dep_entry.stem)
                registered_paths.add(dep_entry.resolve())

            if dep_manifest is not None:
                package_dependencies[dep_name] = list(dep_manifest.dependencies)
                needed.extend(
                    name for name in dep_manifest.dependencies if name not in needed
                )
                for file_name in dep_manifest.files:
                    file_path = _file_entry_to_path(resolved_dep_dir, file_name)
                    resolved_file = _resolve_contained_path(file_path, resolved_dep_dir)
                    if resolved_file is None:
                        raise ProjectGraphError(
                            f"Dependency '{dep_name}' file '{file_name}' escapes "
                            "the package root"
                        )
                    if not file_path.is_file():
                        raise ProjectGraphError(
                            f"File '{file_name}' declared in dependency "
                            f"'{dep_name}' geno.toml not found at {file_path}"
                        )
                    if resolved_file in registered_paths:
                        continue
                    module_name = _validated_module_name(
                        file_path.stem, source=str(file_path)
                    )
                    resolved_files.append(
                        ResolvedFile(
                            module_name=module_name,
                            path=resolved_file,
                            is_dependency=True,
                            package_name=dep_name,
                            graph_name=dependency_private_graph_name(
                                dep_name, module_name
                            ),
                        )
                    )
                    registered_stems.add(file_path.stem)
                    registered_paths.add(resolved_file)

            # Pull in sibling .geno files so intra-dependency imports resolve
            for sibling in _source_files_in(resolved_dep_dir):
                if sibling.stem not in registered_stems:
                    resolved_sibling = _resolve_contained_path(
                        sibling, resolved_dep_dir
                    )
                    if resolved_sibling is None:
                        _logger.warning(
                            "Dependency '%s' sibling escapes package root: %s",
                            dep_name,
                            sibling.name,
                        )
                        continue
                    module_name = _validated_module_name(
                        sibling.stem, source=str(sibling)
                    )
                    resolved_files.append(
                        ResolvedFile(
                            module_name=module_name,
                            path=resolved_sibling,
                            is_dependency=True,
                            package_name=dep_name,
                            graph_name=dependency_private_graph_name(
                                dep_name, module_name
                            ),
                        )
                    )
                    registered_stems.add(sibling.stem)
                    registered_paths.add(resolved_sibling)

            if dep_manifest is not None:
                for resolved_dep in resolved_files:
                    if resolved_dep.package_name == dep_name:
                        resolved_dep.example_policy = dep_manifest.checks_examples

        # A package takes its import name unless another module has that name,
        # as it could while the package had the old one.
        names = {rf.graph_key for rf in resolved_files}
        for rf in resolved_files:
            if rf.package_name is None or rf.graph_name is not None:
                continue
            import_name = package_import_name(rf.package_name, rf.path.stem)
            if import_name not in names:
                import_aliases[rf.module_name] = import_name
                rf.module_name = import_name
                names.add(import_name)
            _validated_module_name(rf.module_name, source=str(rf.path))

        # Check for module name collisions
        seen_modules: Dict[str, ResolvedFile] = {}
        for rf in resolved_files:
            graph_key = rf.graph_key
            existing = seen_modules.get(graph_key)
            if existing is not None:
                raise ProjectGraphError(
                    f"Module name collision: '{graph_key}' is defined by "
                    f"both {existing.path} and {rf.path}"
                )
            seen_modules[graph_key] = rf

        return cls(
            root=root,
            entrypoint=manifest.entrypoint,
            files=resolved_files,
            dependencies=resolved_deps,
            example_policy=manifest.checks_examples,
            package_dependencies=package_dependencies,
            indirect_entries=indirect_entries,
            application_modules=frozenset(
                rf.module_name for rf in resolved_files if not rf.is_dependency
            ),
            import_aliases={
                old_name: import_name
                for old_name, import_name in import_aliases.items()
                if old_name not in seen_modules
            },
            targets=manifest.targets,
            has_manifest=True,
            has_files_list=bool(manifest.files),
        )


def find_skipped_files(path: Path) -> SkippedFiles:
    """The files that checking or testing the directory *path* skips.

    There are none for a file, or for a project that cannot be discovered."""
    if not path.is_dir():
        return SkippedFiles()
    try:
        return ProjectGraph.discover(path).skipped_files()
    except (ProjectGraphError, OSError, ValueError):
        return SkippedFiles()


def _find_project_root(start: Path) -> Path | None:
    """Walk up from *start* looking for geno.toml."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for parent in project_ancestors(current):
        if (parent / "geno.toml").exists():
            return parent
    return None


def _parse_dependency_manifest(dep_dir: Path) -> Manifest | None:
    """Parse a dependency's manifest when present; return None if unusable."""
    dep_manifest = dep_dir / "geno.toml"
    if not dep_manifest.exists():
        return None
    if dep_manifest.is_symlink():
        try:
            resolved_manifest = dep_manifest.resolve(strict=True)
            relative_manifest = resolved_manifest.relative_to(dep_dir.resolve())
        except (OSError, RuntimeError, ValueError) as exc:
            raise ProjectGraphError(
                f"Dependency manifest escapes package root: {dep_manifest}"
            ) from exc
        if ".git" in relative_manifest.parts or not resolved_manifest.is_file():
            raise ProjectGraphError(
                f"Dependency manifest is unsafe or unhashed: {dep_manifest}"
            )
    try:
        from .manifest import parse_manifest

        return parse_manifest(dep_manifest, allow_symlink=True, is_package=True)
    except (OSError, ValueError, RuntimeError) as exc:
        # A corrupt dependency manifest otherwise surfaces as a misleading
        # 'module not found'; WARNING is visible via Python's default handler
        # even without explicit logging config (M-15).
        _logger.warning("Failed to parse dependency manifest %s: %s", dep_manifest, exc)
        return None


def _resolve_dependency_entry(
    dep_dir: Path,
    dep_name: str,
    pascal_name: str,
    dep_manifest: Manifest | None = None,
) -> Path | None:
    """Find the entry file for a dependency package."""
    from .manifest import old_package_import_name

    dep_root = dep_dir.resolve()

    for label, candidate in (
        ("default entrypoint", dep_dir / f"{pascal_name}.geno"),
        ("package-name entrypoint", dep_dir / f"{dep_name}.geno"),
        (
            "old default entrypoint",
            dep_dir / f"{old_package_import_name(dep_name, dep_name)}.geno",
        ),
    ):
        if candidate.is_file():
            resolved = _resolve_contained_path(candidate, dep_root)
            if resolved is not None:
                return resolved
            _logger.warning(
                "Dependency '%s' %s escapes package root: %s",
                dep_name,
                label,
                candidate.name,
            )

    if dep_manifest is not None and dep_manifest.entrypoint:
        candidate = _file_entry_to_path(dep_dir, dep_manifest.entrypoint)
        resolved = _resolve_contained_path(candidate, dep_root)
        if resolved is None:
            _logger.warning(
                "Dependency '%s' entrypoint escapes package root: %s",
                dep_name,
                dep_manifest.entrypoint,
            )
            return None
        if candidate.is_file():
            return resolved

    return None
