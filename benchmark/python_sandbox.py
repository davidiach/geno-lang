"""
Python Solution Namespace
=========================

What a generated Python solution may use, and how the benchmark keeps it
there. The security boundary is the worker process (``geno.sandbox``): no
provider key in its environment, CPU, memory, time and file-size limits, and
:func:`block_host_access`, which refuses files, processes and the network for
the rest of the process. The checks in this module are a second layer in
front of it. They must not fail a correct solution, so every limit they set
is stated in :func:`python_limits`, which the Python prompt carries.
"""

import ast
import builtins
import dataclasses
import functools
import importlib
import math
import operator
import os
import sys
import sysconfig
import textwrap
import types
import typing
from _string import (  # type: ignore[import-not-found]
    formatter_field_name_split,
    formatter_parser,
)
from typing import Any, Callable, Mapping

from geno.sandbox import (
    _DANGEROUS_DUNDERS,
    BLOCKED_ATTRIBUTES,
    SAFE_BUILTINS,
    SAFE_DUNDERS,
    SandboxError,
    _cached_dangerous_dunder_error,
    _create_module_proxy,
    _SafetyVisitor,
)

# The name solutions see as `__name__`, so an `if __name__ == "__main__"`
# block does not run.
NAMESPACE_NAME = "__benchmark_sandbox__"

# Standard modules that reach no file, process or network.
PYTHON_MODULES = (
    "__future__",
    "abc",
    "bisect",
    "collections",
    "collections.abc",
    "copy",
    "csv",
    "dataclasses",
    "datetime",
    "decimal",
    "enum",
    "fractions",
    "functools",
    "graphlib",
    "heapq",
    "io",
    "itertools",
    "json",
    "math",
    "numbers",
    "operator",
    "queue",
    "random",
    "re",
    "statistics",
    "string",
    "textwrap",
    "typing",
    "unicodedata",
    "urllib.parse",
)
_SYS_NAMES = (
    "float_info",
    "getrecursionlimit",
    "maxsize",
    "maxunicode",
    "setrecursionlimit",
    "version_info",
)
# Modules that show a few names only. The worker writes its result with
# `json`, so a solution gets the functions and not the encoder classes.
_MODULE_NAMES = {
    "json": ("JSONDecodeError", "dumps", "loads"),
    "sys": _SYS_NAMES,
    "urllib": ("parse",),
}
_IMPORTABLE = {*PYTHON_MODULES, *_MODULE_NAMES}

_REFUSED_BUILTINS = (
    "breakpoint",
    "compile",
    "dir",
    "eval",
    "exec",
    "exit",
    "globals",
    "help",
    "input",
    "locals",
    "open",
    "quit",
    "vars",
)
# Interactive helpers that `site` adds.
_SITE_BUILTINS = ("copyright", "credits", "license")
_REFUSED_FUNCTIONS = {
    # Both evaluate annotation strings as code.
    "functools": frozenset({"singledispatch", "singledispatchmethod"}),
    # Returns the value of a field name such as "0.__globals__".
    "string": frozenset({"Formatter"}),
}

# Special names a solution may define or read, beside the sandbox's own list.
_DATA_MODEL_NAMES = """
all and bytes ceil complex copy deepcopy delitem divmod enter exit float floor
format iadd iand ifloordiv ilshift imatmul imod imul int invert ior ipow irshift
isub itruediv ixor lshift matmul missing or post_init radd rand rdivmod reversed
rfloordiv rlshift rmatmul rmod rmul ror round rpow rrshift rshift rsub rtruediv
rxor setitem slots trunc xor
"""
_ORDINARY_DUNDERS = SAFE_DUNDERS | {f"__{name}__" for name in _DATA_MODEL_NAMES.split()}
_REFUSED_ATTRIBUTES = BLOCKED_ATTRIBUTES - {"format", "format_map"}


def python_limits(timeout_seconds: float = 5.0) -> str:
    """Return the limits of a Python solution, for its prompt and the docs."""
    limits = (
        f"These standard modules can be imported: {_code_list(PYTHON_MODULES)}. "
        "`json` has only `dumps`, `loads` and `JSONDecodeError`. `sys` can be "
        f"imported and has only {_code_list(_SYS_NAMES)}. Any other import fails.",
        f"These builtins are missing: {_code_list(_REFUSED_BUILTINS)}.",
        "Classes, decorators, dataclasses and the usual special methods work. "
        "Metaclasses and `type` with three arguments do not, and a class cannot "
        f"define {_code_list(tuple(sorted(_DANGEROUS_DUNDERS)))} or "
        "`__match_args__`.",
        "`__class__`, `__name__` and `__doc__` can be read; other special attributes "
        "such as `__dict__` and `__globals__` cannot, also not with `getattr` or a "
        "format string.",
        "`functools.singledispatch`, `string.Formatter`, `dataclasses.make_dataclass`, "
        "`typing.get_type_hints` and `typing.ForwardRef` are missing, and "
        "`functools.wraps` takes only the function.",
        "What `print` writes is discarded. Only the returned value is checked, and it "
        "must be plain data: numbers, `bool`, `str`, `None`, lists, tuples, dicts or "
        "sets.",
        f"Each call may take {timeout_seconds:g} seconds, the process may use 512 MB "
        "of memory, and the recursion limit is Python's default until "
        "`sys.setrecursionlimit` changes it.",
    )
    lines = [
        "Your code runs in a separate process without files, network or other",
        "processes.",
    ]
    for limit in limits:
        lines += textwrap.wrap(
            limit,
            width=80,
            initial_indent="- ",
            subsequent_indent="  ",
            break_on_hyphens=False,
        )
    return "\n".join(lines) + "\n"


def _code_list(names: tuple[str, ...]) -> str:
    return ", ".join(f"`{name}`" for name in names)


class SolutionRefused(RuntimeError):
    """A solution used something the benchmark does not offer."""


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def _is_refused_attribute(name: str) -> bool:
    return name in _REFUSED_ATTRIBUTES or (
        _is_dunder(name) and name not in _ORDINARY_DUNDERS
    )


def _checked_name(name: Any) -> str:
    """Validate a computed attribute name; a `str` subclass could lie."""
    if type(name) is not str:
        raise TypeError("attribute name must be a string")
    if _is_refused_attribute(name):
        raise SolutionRefused(
            f"Access to attribute '{name}' is not allowed in sandboxed Python code"
        )
    return name


# =============================================================================
# Static checks
# =============================================================================


class _SolutionVisitor(_SafetyVisitor):
    """The shared static checks, without the ones that ordinary code fails."""

    def _import(self, module: str) -> bool:
        return module in _IMPORTABLE

    def visit_Import(self, node: ast.Import) -> None:
        names = [alias for alias in node.names if not self._import(alias.name)]
        if names:
            super().visit_Import(ast.Import(names=names))
        self._check_aliases(node.names)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not self._import(node.module or ""):
            super().visit_ImportFrom(node)
        self._check_aliases(node.names)

    def _check_aliases(self, aliases: list[ast.alias]) -> None:
        for alias in aliases:
            self._check_name(alias.asname or alias.name)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id in _REFUSED_BUILTINS:
            self.warnings.append(f"Potentially dangerous call: {node.func.id}()")
        self.generic_visit(node)

    def _skip(self, node: ast.AST) -> None:
        self.generic_visit(node)

    # Computed attribute names are checked when they are used, and a refused
    # builtin stays refused under another name.
    visit_Assign = visit_BinOp = visit_Constant = _skip

    def visit_Attribute(self, node: ast.Attribute) -> None:
        reads_class = node.attr == "__class__" and isinstance(node.ctx, ast.Load)
        if _is_refused_attribute(node.attr) and not reads_class:
            self.warnings.append(f"Potentially dangerous attribute access: {node.attr}")
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._check_name(node.name)
        if any(keyword.arg == "metaclass" for keyword in node.keywords):
            self.warnings.append(f"Class '{node.name}' sets a metaclass")
        self.generic_visit(node)

    def visit_MatchClass(self, node: ast.MatchClass) -> None:
        # A class pattern reads attributes: `case object(__globals__=g)`.
        for name in node.kwd_attrs:
            self._check_name(name)
        self.generic_visit(node)

    def _check_name(self, name: str) -> None:
        if _is_refused_attribute(name) and name not in PYTHON_MODULES:
            self.warnings.append(f"Special name {name} is not allowed")

    def generic_visit(self, node: ast.AST) -> None:
        """Check every name the code binds or reads, wherever it stands."""
        if isinstance(node, ast.Name):
            self._check_name(node.id)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            self._check_name(node.name)
        elif isinstance(node, ast.arg):
            self._check_name(node.arg)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            for name in node.names:
                self._check_name(name)
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar):
            if node.name is not None:
                self._check_name(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            self._check_name(node.rest)
        super().generic_visit(node)


class _RouteAttributes(ast.NodeTransformer):
    """Send `s.format` and `x.__class__` through the checked versions."""

    _HELPERS = {
        "format": "__benchmark_format__",
        "format_map": "__benchmark_format_map__",
        "__class__": "__benchmark_class__",
    }

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        helper = self._HELPERS.get(node.attr)
        if helper is None or not isinstance(node.ctx, ast.Load):
            return node
        call = ast.Call(
            func=ast.Name(id=helper, ctx=ast.Load()), args=[node.value], keywords=[]
        )
        return ast.fix_missing_locations(ast.copy_location(call, node))


def prepare_solution(source: str) -> tuple[ast.Module, list[str]]:
    """Parse a solution; return the tree to run and why it may not run."""
    tree = ast.parse(source, "<solution>")
    visitor = _SolutionVisitor()
    visitor.visit(tree)
    dunder_error = _cached_dangerous_dunder_error(source)
    if dunder_error is not None:
        visitor.warnings.append(dunder_error)
    return _RouteAttributes().visit(tree), visitor.warnings


# =============================================================================
# Runtime namespace
# =============================================================================


def _check_format_text(text: str, depth: int = 0) -> None:
    """Refuse a format string that reads a refused attribute."""
    if depth > 2:
        raise ValueError("Max string recursion exceeded")
    for _literal, field_name, spec, _conversion in formatter_parser(text):
        if field_name is None:
            continue
        for is_attribute, name in formatter_field_name_split(field_name)[1]:
            if is_attribute:
                _checked_name(name)
        if spec:
            _check_format_text(spec, depth + 1)


def _checked_format(method: str) -> Callable[[Any], Any]:
    """Return what `value.format` means, with the fields of a string checked."""
    real = getattr(str, method)

    def call(text: Any, *args: Any, **kwargs: Any) -> str:
        if not isinstance(text, str):
            raise TypeError(f"str.{method}() needs a string")
        exact = str.__str__(text)
        _check_format_text(exact)
        return str(real(exact, *args, **kwargs))

    def read(value: Any) -> Any:
        if value is str:
            return call
        if isinstance(value, str) and getattr(type(value), method) is real:
            return functools.partial(call, value)
        return getattr(value, method)

    return read


_read_format = _checked_format("format")
_read_format_map = _checked_format("format_map")


def _checked_getattr(value: Any, name: Any, *default: Any) -> Any:
    _checked_name(name)
    if name == "format" and hasattr(value, name):
        return _read_format(value)
    if name == "format_map" and hasattr(value, name):
        return _read_format_map(value)
    return getattr(value, name, *default)


def _checked_hasattr(value: Any, name: Any) -> bool:
    return hasattr(value, _checked_name(name))


def _checked_setattr(value: Any, name: Any, new: Any) -> None:
    setattr(value, _checked_name(name), new)


def _checked_delattr(value: Any, name: Any) -> None:
    delattr(value, _checked_name(name))


def _checked_attrgetter(*names: Any) -> Any:
    for name in names:
        if type(name) is not str:
            raise TypeError("attribute name must be a string")
        for part in name.split("."):
            _checked_name(part)
    return operator.attrgetter(*names)


def _checked_methodcaller(name: Any, /, *args: Any, **kwargs: Any) -> Any:
    _checked_name(name)
    return lambda value: _checked_getattr(value, name)(*args, **kwargs)


def _plain_wraps(wrapped: Any) -> Callable[[Any], Any]:
    return functools.wraps(wrapped)


def _plain_update_wrapper(wrapper: Any, wrapped: Any) -> Any:
    return functools.update_wrapper(wrapper, wrapped)


class _Discarded:
    """Stands for stdout: accepts text and keeps none of it."""

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass


def _discarding_print(
    *values: Any,
    sep: str | None = " ",
    end: str | None = "\n",
    file: Any = None,
    flush: bool = False,
) -> None:
    print(*values, sep=sep, end=end, file=file or _Discarded(), flush=flush)


def _module_overrides(name: str) -> dict[str, Any]:
    """Values a module view shows instead of the shared proxy's answer."""
    if name == "collections":
        return {"abc": module_view("collections.abc")}
    if name == "dataclasses":
        return {"replace": dataclasses.replace}
    if name == "functools":
        return {"update_wrapper": _plain_update_wrapper, "wraps": _plain_wraps}
    if name == "math":  # The worker's CPU and memory limits hold for these.
        return {
            "comb": math.comb,
            "factorial": math.factorial,
            "perm": math.perm,
        }
    if name == "operator":
        return {
            "attrgetter": _checked_attrgetter,
            "methodcaller": _checked_methodcaller,
        }
    if name == "typing":  # Base classes: a class statement needs the originals.
        return {"NamedTuple": typing.NamedTuple, "TypedDict": typing.TypedDict}
    if name == "urllib":
        return {"parse": module_view("urllib.parse")}
    return {}


@functools.cache
def module_view(name: str) -> Any:
    """Return a read-only view of a standard module."""
    module = importlib.import_module(name)
    proxy = _create_module_proxy(module)
    only = _MODULE_NAMES.get(name)
    refused = _REFUSED_FUNCTIONS.get(name, frozenset())
    overrides = _module_overrides(name)

    def read(attribute: str) -> Any:
        if attribute in overrides:
            return overrides[attribute]
        if attribute in refused or (only and attribute not in only):
            raise AttributeError(
                f"module {name!r} has no attribute {attribute!r} in "
                "sandboxed Python code"
            )
        return getattr(proxy, attribute)

    def exported() -> list[str]:
        """The names `from module import *` binds."""
        names = only or getattr(module, "__all__", None) or vars(module)
        public = []
        for candidate in names:
            if candidate.startswith("_"):
                continue
            try:
                read(candidate)
            except (AttributeError, SandboxError):
                continue
            public.append(candidate)
        return public

    class ModuleView:
        __slots__ = ()

        def __getattribute__(self, attribute: str) -> Any:
            if attribute == "__all__":
                return exported()
            if attribute == "__name__":
                return name
            return read(attribute)

        def __repr__(self) -> str:
            return f"<module {name!r}>"

    return ModuleView()


def _import_module(
    name: str,
    globals: Mapping[str, Any] | None = None,
    locals: Mapping[str, Any] | None = None,
    fromlist: Any = (),
    level: int = 0,
) -> Any:
    if isinstance(fromlist, list):
        # CPython's own import, made in C with a list: `strptime` and the text of
        # large ints need one. It reads `sys.modules`, so nothing is returned.
        importlib.import_module(name)
        return None
    if level != 0 or name not in _IMPORTABLE:
        raise ImportError(
            f"Blocked operation: __import__({name!r}) is not allowed in "
            f"sandboxed Python code"
        )
    return module_view(name if fromlist else name.partition(".")[0])


def solution_namespace() -> dict[str, Any]:
    """Create the global namespace a solution runs in.

    The namespace belongs to a registered module, because `dataclasses` and
    `typing` look up the module of the classes they process.
    """
    allowed = {
        name: value
        for name, value in vars(builtins).items()
        if not name.startswith("_") and name not in _SITE_BUILTINS
    }

    def refuse(name: str) -> Callable[..., None]:
        def refused(*args: Any, **kwargs: Any) -> None:
            raise SolutionRefused(
                f"Blocked operation: {name}() is not allowed in sandboxed Python code"
            )

        refused.__name__ = name
        return refused

    allowed.update(
        {
            "__build_class__": builtins.__build_class__,
            "__debug__": __debug__,
            "__import__": _import_module,
            "__benchmark_class__": SAFE_BUILTINS["type"],
            "__benchmark_format__": _read_format,
            "__benchmark_format_map__": _read_format_map,
            "delattr": _checked_delattr,
            "getattr": _checked_getattr,
            "hasattr": _checked_hasattr,
            "print": _discarding_print,
            "setattr": _checked_setattr,
            # Cannot return or call a metaclass.
            "type": SAFE_BUILTINS["type"],
        }
    )
    for name in _REFUSED_BUILTINS:
        allowed[name] = refuse(name)
    module = types.ModuleType(NAMESPACE_NAME)
    sys.modules[NAMESPACE_NAME] = module
    namespace = vars(module)
    namespace["__builtins__"] = allowed
    return namespace


# =============================================================================
# Results
# =============================================================================


class ForeignValue:
    """Stands for a returned value that is not plain data. It equals nothing."""

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text


def plain_result(value: Any) -> Any:
    """Copy a returned value into builtin types, before it is compared.

    Comparing must run no code of the solution: a class whose `__eq__` always
    returns true would pass every test.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int.__pos__(value)
    if isinstance(value, float):
        return float.__pos__(value)
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, list):
        return [plain_result(item) for item in list.__iter__(value)]
    if isinstance(value, tuple):
        return tuple(plain_result(item) for item in tuple.__iter__(value))
    if isinstance(value, dict):
        return {
            plain_result(key): plain_result(item) for key, item in dict.items(value)
        }
    if isinstance(value, set):
        return {plain_result(item) for item in set.__iter__(value)}
    if isinstance(value, frozenset):
        return frozenset(plain_result(item) for item in frozenset.__iter__(value))
    try:
        text = repr(value)
    except Exception:
        text = "<value without a text form>"
    return ForeignValue(str.__str__(text))


# =============================================================================
# Host access
# =============================================================================

_REFUSED_EVENTS = (
    "_winapi.",
    "ctypes.",
    "fcntl.",
    "gc.",
    "mmap.",
    "msvcrt.",
    "open",
    "os.",
    "pty.",
    "resource.",
    "shutil.",
    "signal.",
    "socket.",
    "sqlite3.",
    "subprocess.",
    "sys.setprofile",
    "sys.settrace",
    "syslog.",
    "tempfile.",
    "winreg.",
)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _library_directories() -> tuple[str, ...]:
    paths = [
        os.path.dirname(os.__file__),
        sysconfig.get_path("platstdlib"),
        os.path.join(sys.base_exec_prefix, "DLLs"),
    ]
    paths += [os.path.realpath(path) for path in paths]
    return tuple({os.path.join(path, "") for path in paths})


def block_host_access() -> None:
    """Refuse files, processes, sockets and native code from now on.

    Uses an audit hook, which Python code cannot remove, so the refusal holds
    for code that got past the namespace above. It lasts as long as the
    process: call it only in a worker. Reading the standard library stays
    possible, because some of its modules import others when first used.
    """
    library = _library_directories()

    def reads_library(event: str, args: tuple[Any, ...]) -> bool:
        path = args[0] if args else None
        if type(path) is not str or os.pardir in path:
            return False
        if event == "open" and (
            args[1] not in (None, "r", "rb") or args[2] & _WRITE_FLAGS
        ):
            return False
        return os.path.join(path, "").startswith(library)

    def refuse(event: str, args: tuple[Any, ...]) -> None:
        if not event.startswith(_REFUSED_EVENTS):
            return
        if event in ("open", "os.listdir") and reads_library(event, args):
            return
        # Importing skips a directory that it may not read.
        raise PermissionError(
            f"Blocked operation: {event} is not allowed in sandboxed Python code"
        )

    sys.addaudithook(refuse)
