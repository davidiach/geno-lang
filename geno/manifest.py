"""
Manifest parsing for geno.toml
==============================

Reads and writes the ``[dependencies]`` section of a Geno project manifest.
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]


def kebab_to_pascal(name: str) -> str:
    """Convert a kebab-case package name to a PascalCase import name.

    Examples:
        "http-utils" -> "HttpUtils"
        "json-parser" -> "JsonParser"
        "url" -> "Url"
        "my-lib" -> "MyLib"
        "MyLib" -> "MyLib"

    If the name can't cleanly map (empty segments, non-alpha characters),
    returns the original name unchanged.
    """
    parts = name.split("-")
    if any(not part or not part.isalpha() for part in parts):
        return name
    return "".join(part[0].upper() + part[1:] for part in parts)


def pascal_to_kebab(name: str) -> str:
    """Convert a PascalCase import name to a kebab-case package name.

    Examples:
        "HttpUtils" -> "http-utils"
        "JsonParser" -> "json-parser"
        "Url" -> "url"
    """
    result: list[str] = []
    for char in name:
        if char.isupper() and result:
            result.append("-")
        result.append(char.lower())
    return "".join(result)


def package_import_name(name: str, entry_module: str) -> str:
    """The module name a project imports the package ``name`` by.

    A name that does not convert to PascalCase (``my_lib``, ``utf8``) leaves
    the package's entry module under the name of its file.
    """
    return kebab_to_pascal(name) if can_map_to_pascal(name) else entry_module


def old_package_import_name(name: str, entry_module: str) -> str:
    """The name that ``package_import_name`` gave until Geno 0.7.

    It lowercased the inner capitals of ``MyLib`` and took ``Utils`` for a name
    that does not convert. Programs that import such a package still use it.
    """
    if not can_map_to_pascal(name):
        return entry_module
    old_name = "".join(part.capitalize() for part in name.split("-"))
    return old_name if old_name != name else entry_module


def can_map_to_pascal(name: str) -> bool:
    """Check whether a package name can be cleanly mapped to PascalCase."""
    pascal = kebab_to_pascal(name)
    return pascal != name or (bool(name) and name[0].isupper() and name.isalpha())


_WINDOWS_RESERVED_DEPENDENCY_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_MANIFEST_ENTRYPOINT_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
_DEPENDENCY_NAME_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*|[A-Za-z]+(?:-[A-Za-z]+)*)$"
)
_MODULE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_PROJECT_CONFIG_BYTES = 1024 * 1024
# Strictest first.
VALID_EXAMPLE_POLICIES: tuple[str, ...] = ("all", "exported", "off")


def module_example_policy(policy: str | None, own_policy: str | None) -> str:
    """The example policy for one module of a project checked under ``policy``.

    A dependency's own manifest (``own_policy``) may relax the requirement,
    since the project cannot add examples to it, but never tightens it.
    """
    return max(policy or "all", own_policy or "all", key=VALID_EXAMPLE_POLICIES.index)


def _read_bounded_regular_text(
    path: Path,
    *,
    label: str,
    allow_symlink: bool = False,
) -> str:
    """Read a small UTF-8 config from a regular file without unsafe following.

    A byte order mark at its start is no part of the text."""
    return _read_bounded_regular_bytes(
        path, label=label, allow_symlink=allow_symlink
    ).decode("utf-8-sig")


def _read_bounded_regular_bytes(
    path: Path,
    *,
    label: str,
    allow_symlink: bool = False,
) -> bytes:
    """Read a small config's bytes from a regular file without unsafe following."""
    if path.is_symlink() and not allow_symlink:
        raise ValueError(f"{label} must not be a symbolic link: {path}")
    flags = os.O_RDONLY
    # Open FIFOs without waiting for a writer so the descriptor-level regular
    # file check below can reject them. This also covers a replacement racing
    # with a path-level check, and does not change regular-file reads.
    flags |= getattr(os, "O_NONBLOCK", 0)
    if not allow_symlink and hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(f"Could not safely open {label}: {path}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} must be a regular file: {path}")
        if info.st_size > _MAX_PROJECT_CONFIG_BYTES:
            raise ValueError(f"{label} is too large: {path}")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(_MAX_PROJECT_CONFIG_BYTES + 1)
        if len(data) > _MAX_PROJECT_CONFIG_BYTES:
            raise ValueError(f"{label} is too large: {path}")
        return data
    finally:
        if fd >= 0:
            os.close(fd)


def validate_dependency_name(name: str) -> None:
    """Validate dependency name is safe for filesystem use under geno_modules."""
    path_name = Path(name)
    windows_stem = name.rstrip(" .").split(".", 1)[0].upper()
    if (
        not _DEPENDENCY_NAME_RE.fullmatch(name)
        or not name
        or "\x00" in name
        or ":" in name
        or path_name.is_absolute()
        or "/" in name
        or "\\" in name
        or "." in name
        or any(part in {"", ".", ".."} for part in path_name.parts)
        or windows_stem in _WINDOWS_RESERVED_DEPENDENCY_NAMES
    ):
        raise ValueError(
            f"Invalid dependency name '{name}': must be a simple module name"
        )


def validate_module_name(name: str) -> None:
    """Validate a module name before a backend emits it as an identifier."""
    if not _MODULE_NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid module name '{name}': must be a single ASCII identifier"
        )


def validate_manifest_entrypoint(entrypoint: str) -> None:
    """Validate manifest entrypoint names before they become filesystem paths."""
    if not _MANIFEST_ENTRYPOINT_RE.fullmatch(entrypoint):
        raise ValueError(
            f"Invalid manifest entrypoint '{entrypoint}': must be a single "
            "PascalCase module name"
        )


def _optional_string(raw: dict, key: str) -> str | None:
    """Return an optional string manifest field, or raise for invalid types."""
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, str):
        raise ValueError(f"Manifest field '{key}' must be a string")
    return value


def _string_list(raw: dict, key: str, *, label: str | None = None) -> list[str]:
    """Return a list-of-strings manifest field, or raise for invalid types."""
    value = raw.get(key, [])
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        field = label or key
        raise ValueError(f"Manifest field '{field}' must be a list of strings")
    return list(value)


@dataclass
class Dependency:
    """A single git-based dependency."""

    name: str
    git: str
    branch: str = "main"
    tag: str | None = None  # semver tag, e.g. "v0.3.0"
    # What keeps a package's own manifest from saying what to install
    problem: str | None = None


@dataclass
class Manifest:
    """Parsed representation of geno.toml."""

    entrypoint: str | None = None
    files: list[str] = field(default_factory=list)
    dependencies: Dict[str, Dependency] = field(default_factory=dict)
    name: str | None = None
    version: str | None = None
    targets: list[str] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)  # exported module names
    checks_examples: str = "all"  # [checks] examples = "all" | "exported" | "off"
    _raw: dict = field(default_factory=dict, repr=False)


def read_manifest_bytes(path: Path) -> bytes:
    """Return geno.toml's exact bytes, read as safely as ``parse_manifest`` reads it.

    The package manager keeps these to tell whether the file changed under it
    and to put the same bytes back when it rolls a change back.
    """
    return _read_bounded_regular_bytes(path, label="Geno manifest")


_KNOWN_TOP_LEVEL_KEYS = frozenset(
    {
        "name",
        "version",
        "entrypoint",
        "targets",
        "files",
        "target",
        "dependencies",
        "exports",
        "checks",
    }
)
_SECTION_KEYS = {"exports": ("modules",), "checks": ("examples",)}
_DEPENDENCY_KEYS = ("git", "branch", "tag")

_LOGGER = logging.getLogger(__name__)
# A command reads the manifest several times, and says this once.
_WARNED_MANIFESTS: set[tuple[Path, str]] = set()


def _unknown_dependency_key(name: str, info: dict) -> str | None:
    """Why the table of dependency *name* does not say what to install."""
    unknown = next((key for key in info if key not in _DEPENDENCY_KEYS), None)
    if unknown is None:
        return None
    message = (
        f"Dependency '{name}' has an unknown key '{unknown}'. "
        "The keys are 'git', 'branch' and 'tag'"
    )
    if unknown in {"rev", "revision", "commit", "sha", "ref"}:
        message += (
            ". Pinning a commit is not supported: name a tag with 'tag', and "
            "commit geno.lock, which records the commit that was installed"
        )
    return message


def _unknown_key_warnings(raw: dict) -> list[str]:
    """What to say about the keys of a manifest that Geno does not read."""
    from difflib import get_close_matches

    def describe(key: str, label: str, known: Iterable[str], prefix: str = "") -> str:
        close = get_close_matches(key, sorted(known), n=1, cutoff=0.6)
        hint = f" Did you mean '{prefix}{close[0]}'?" if close else ""
        return f"unknown {label} is ignored.{hint}"

    warnings = []
    for key, value in raw.items():
        known_keys = _SECTION_KEYS.get(key)
        if known_keys is not None and isinstance(value, dict):
            warnings += [
                describe(item, f"key '{key}.{item}'", known_keys, f"{key}.")
                for item in value
                if item not in known_keys
            ]
        elif key not in _KNOWN_TOP_LEVEL_KEYS:
            label = f"section [{key}]" if isinstance(value, dict) else f"key '{key}'"
            warnings.append(describe(key, label, _KNOWN_TOP_LEVEL_KEYS))
    return warnings


def parse_manifest(
    path: Path, *, allow_symlink: bool = False, is_package: bool = False
) -> Manifest:
    """Parse a geno.toml file into a Manifest.

    For an installed package (``is_package``) an unknown key of a dependency is
    left in its ``problem`` for the installer to report, and other unknown keys
    are not mentioned: whoever uses the package cannot correct them."""
    text = _read_bounded_regular_text(
        path, label="Geno manifest", allow_symlink=allow_symlink
    )
    manifest = parse_manifest_text(text, is_package=is_package)
    if not is_package:
        for warning in _unknown_key_warnings(manifest._raw):
            if (path, warning) not in _WARNED_MANIFESTS:
                _WARNED_MANIFESTS.add((path, warning))
                _LOGGER.warning("Warning: %s: %s", path.name, warning)
    return manifest


def parse_manifest_text(text: str, *, is_package: bool = False) -> Manifest:
    """Parse the text of a geno.toml file; see ``parse_manifest``."""
    if tomllib is None:
        raise RuntimeError(
            "TOML parsing not available. Install tomli for Python < 3.11."
        )
    raw = tomllib.loads(text)

    files = _string_list(raw, "files")
    targets = _string_list(raw, "targets") if "targets" in raw else []
    if not targets and "target" in raw:
        target = _optional_string(raw, "target")
        if target is not None:
            targets = [target]

    dependencies = raw.get("dependencies", {})
    if not isinstance(dependencies, dict):
        raise ValueError("Manifest field 'dependencies' must be a table")

    deps: Dict[str, Dependency] = {}
    for dep_name, info in dependencies.items():
        validate_dependency_name(dep_name)
        if not isinstance(info, dict) or "git" not in info:
            raise ValueError(
                f"Dependency '{dep_name}' must have a 'git' key with a URL"
            )
        git = info["git"]
        if not isinstance(git, str):
            raise ValueError(f"Dependency '{dep_name}' field 'git' must be a string")
        branch = info.get("branch", "main")
        if not isinstance(branch, str):
            raise ValueError(f"Dependency '{dep_name}' field 'branch' must be a string")
        tag = info.get("tag")
        if tag is not None and not isinstance(tag, str):
            raise ValueError(f"Dependency '{dep_name}' field 'tag' must be a string")
        problem = _unknown_dependency_key(dep_name, info)
        if problem is not None and not is_package:
            raise ValueError(problem)
        deps[dep_name] = Dependency(
            name=dep_name,
            git=git,
            branch=branch,
            tag=tag,
            problem=problem,
        )

    # Parse exports section
    exports_section = raw.get("exports", {})
    if not isinstance(exports_section, dict):
        raise ValueError("Manifest field 'exports' must be a table")
    export_modules = _string_list(exports_section, "modules", label="exports.modules")

    # Parse checks section ([checks] examples = "all" | "exported" | "off")
    checks_section = raw.get("checks", {})
    if not isinstance(checks_section, dict):
        raise ValueError("Manifest field 'checks' must be a table")
    checks_examples = checks_section.get("examples", "all")
    if not isinstance(checks_examples, str):
        raise ValueError("Manifest field 'checks.examples' must be a string")
    if checks_examples not in VALID_EXAMPLE_POLICIES:
        allowed = ", ".join(f'"{item}"' for item in VALID_EXAMPLE_POLICIES)
        raise ValueError(
            f"Invalid checks.examples value '{checks_examples}' in geno.toml; "
            f"expected one of {allowed}"
        )

    entrypoint = _optional_string(raw, "entrypoint")
    if entrypoint is not None:
        validate_manifest_entrypoint(entrypoint)

    return Manifest(
        entrypoint=entrypoint,
        files=files,
        dependencies=deps,
        name=_optional_string(raw, "name"),
        version=_optional_string(raw, "version"),
        targets=targets,
        exports=export_modules,
        checks_examples=checks_examples,
        _raw=raw,
    )


# Everything a TOML basic string cannot hold as written.
_TOML_ESCAPES = {
    **{code: f"\\u{code:04X}" for code in (*range(0x20), 0x7F)},
    ord("\t"): "\\t",
    ord("\n"): "\\n",
    ord("\r"): "\\r",
    ord('"'): '\\"',
    ord("\\"): "\\\\",
}


def _toml_escape(value: str) -> str:
    """Escape a string for use in a TOML quoted value."""
    return value.translate(_TOML_ESCAPES)


_BARE_TOML_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _serialize_toml_key(key: str) -> str:
    """Serialize a TOML key, quoting it when required."""
    if _BARE_TOML_KEY_RE.fullmatch(key):
        return key
    return f'"{_toml_escape(key)}"'


def _serialize_toml_value(value: object) -> str:
    """Serialize a single TOML value to a string."""
    if isinstance(value, str):
        return f'"{_toml_escape(value)}"'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value)
    if isinstance(value, list):
        items = ", ".join(_serialize_toml_value(v) for v in value)
        return f"[{items}]"
    if isinstance(value, dict):
        items = ", ".join(
            f"{_serialize_toml_key(key)} = {_serialize_toml_value(item)}"
            for key, item in value.items()
        )
        return f"{{ {items} }}"
    return f'"{_toml_escape(str(value))}"'


def _append_toml_table(
    lines: list[str], key_path: list[str], table: dict[str, object]
) -> None:
    """Append a TOML table, recursing into nested subtables."""
    lines.append(f"[{'.'.join(_serialize_toml_key(part) for part in key_path)}]")

    nested_tables: list[tuple[str, dict[str, object]]] = []
    for key, value in table.items():
        if isinstance(value, dict):
            nested_tables.append((key, value))
        else:
            lines.append(f"{_serialize_toml_key(key)} = {_serialize_toml_value(value)}")

    if nested_tables and lines[-1] != "":
        lines.append("")
    for index, (key, value) in enumerate(nested_tables):
        _append_toml_table(lines, [*key_path, key], value)
        if index != len(nested_tables) - 1:
            lines.append("")


def _unknown_keys(table: object, known: set[str]) -> list[str]:
    """The lines for the keys of a parsed *table* that Geno does not read."""
    if not isinstance(table, dict):
        return []
    return [
        f"{_serialize_toml_key(key)} = {_serialize_toml_value(value)}"
        for key, value in table.items()
        if key not in known
    ]


def atomic_write_text(path: Path, text: str, *, newline: str | None = None) -> None:
    """Write ``text`` to ``path`` atomically.

    ``newline`` is that of ``open``: ``""`` writes the line endings of ``text``.

    Writes a sibling temp file, flushes and fsyncs it, then ``os.replace``s it
    over the target — an atomic rename on the same filesystem. A crash or Ctrl-C
    therefore leaves either the previous file or the fully-written new one, never
    a truncated/corrupt file (unlike a plain ``write_text`` that truncates first).
    """

    def _replacement_mode() -> int:
        try:
            return stat.S_IMODE(path.stat().st_mode)
        except FileNotFoundError:
            current_umask = os.umask(0)
            os.umask(current_umask)
            return 0o666 & ~current_umask

    directory = path.parent
    fd, tmp_name = tempfile.mkstemp(
        dir=directory, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, _replacement_mode())
        os.replace(tmp_name, path)
    except BaseException:
        # Never leak the temp file, and leave the original untouched.
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_manifest(manifest: Manifest, path: Path) -> None:
    """Write a Manifest back to geno.toml (TOML format).

    Keys that Geno does not read are preserved; comments are not.
    """
    if manifest.entrypoint is not None:
        validate_manifest_entrypoint(manifest.entrypoint)
    for dep_name in manifest.dependencies:
        validate_dependency_name(dep_name)

    lines: list[str] = []

    if manifest.name:
        lines.append(f'name = "{_toml_escape(manifest.name)}"')
    if manifest.version:
        lines.append(f'version = "{_toml_escape(manifest.version)}"')
    if manifest.entrypoint:
        lines.append(f'entrypoint = "{_toml_escape(manifest.entrypoint)}"')

    if manifest.targets:
        targets_str = ", ".join(f'"{_toml_escape(t)}"' for t in manifest.targets)
        lines.append(f"targets = [{targets_str}]")

    if manifest.files:
        lines.append("files = [")
        for f in manifest.files:
            lines.append(f'    "{_toml_escape(f)}",')
        lines.append("]")

    # Preserve unknown top-level keys from the original TOML
    for key, value in manifest._raw.items():
        if key not in _KNOWN_TOP_LEVEL_KEYS and not isinstance(value, dict):
            lines.append(f"{_serialize_toml_key(key)} = {_serialize_toml_value(value)}")

    other_exports = _unknown_keys(manifest._raw.get("exports"), {"modules"})
    if manifest.exports or other_exports:
        lines.append("")
        lines.append("[exports]")
        if manifest.exports:
            lines.append("modules = [")
            for m in manifest.exports:
                lines.append(f'    "{_toml_escape(m)}",')
            lines.append("]")
        lines.extend(other_exports)

    raw_checks = manifest._raw.get("checks")
    if manifest.checks_examples != "all" or isinstance(raw_checks, dict):
        checks_out = dict(raw_checks) if isinstance(raw_checks, dict) else {}
        checks_out["examples"] = manifest.checks_examples
        lines.append("")
        _append_toml_table(lines, ["checks"], checks_out)

    if manifest.dependencies:
        lines.append("")
        raw_dependencies = manifest._raw.get("dependencies", {})
        for dep_name, dep in manifest.dependencies.items():
            lines.append(f"[dependencies.{_serialize_toml_key(dep_name)}]")
            lines.append(f'git = "{_toml_escape(dep.git)}"')
            if dep.tag:
                lines.append(f'tag = "{_toml_escape(dep.tag)}"')
            if dep.branch != "main":
                lines.append(f'branch = "{_toml_escape(dep.branch)}"')
            lines.extend(
                _unknown_keys(raw_dependencies.get(dep_name), {"git", "branch", "tag"})
            )
            lines.append("")

    for key, value in manifest._raw.items():
        if key not in _KNOWN_TOP_LEVEL_KEYS and isinstance(value, dict):
            _append_toml_table(lines, [key], value)
            lines.append("")

    atomic_write_text(path, "\n".join(lines) + "\n")
