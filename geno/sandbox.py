"""
Geno Sandbox
================

Provides a secure execution environment for Geno programs.
Restricts access to dangerous operations like file I/O, network,
and system commands.
"""

import ast
import base64
import errno
import hashlib
import io
import json
import logging
import math
import os
import platform
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types as _types
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Collection, Mapping

from .capabilities import ISOLATED_HOST_PRIVATE_NAMES
from .execution_limits import (
    DEFAULT_INTERPRETER_MAX_STEPS,
    DEFAULT_MAX_RECURSION_DEPTH,
    DEFAULT_PROCESS_MAX_MEMORY_BYTES,
    INLINE_RECURSION_LIMIT,
)


def _int_from_decimal_digits(digits: str) -> int:
    # Under 500 digits stays below CPython's lowest int_max_str_digits setting (640).
    if len(digits) < 500:
        return int(digits)
    half = len(digits) // 2
    right = len(digits) - half
    scale = int(10**right)
    return _int_from_decimal_digits(digits[:half]) * scale + _int_from_decimal_digits(
        digits[half:]
    )


def _parse_json_int(text: str) -> int:
    """Parse a JSON integer token without hitting CPython's digit limit.

    Kept local to ``geno.sandbox`` so the isolated ``geno run`` parent never
    imports ``geno.values``.
    """
    try:
        return int(text)
    except ValueError as err:
        if "integer string conversion" not in str(err):
            raise
    negative = text.startswith("-")
    digits = text[1:] if negative else text
    if not digits or not digits.isascii() or not digits.isdigit():
        raise ValueError(f"invalid literal for int() with base 10: {text!r}")
    value = _int_from_decimal_digits(digits)
    return -value if negative else value


if TYPE_CHECKING:
    from .isolated_host import IsolatedRunPolicy
    from .tokens import SourceLocation

logger = logging.getLogger(__name__)


def _sandbox_debug_enabled() -> bool:
    """Return True when GENO_SANDBOX_DEBUG requests worker traceback capture."""
    return os.environ.get("GENO_SANDBOX_DEBUG", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


class SandboxError(Exception):
    """Base exception for sandbox violations.

    ``location`` is where in the Geno program the limit was reached, when
    the raiser knows it (the interpreter's recursion, step and cooperative
    timeout checks set it), and ``geno_stack`` the raw Geno call stack the
    interpreter captured as the error unwound (proposal 0018). Neither ever
    enters the message.
    """

    location: "SourceLocation | None" = None
    geno_stack: Any = None


class SecurityViolation(SandboxError):
    """Raised when code attempts a blocked operation."""

    pass


class ResourceLimitExceeded(SandboxError):
    """Raised when resource limits are exceeded."""

    # "memory" when the memory ran out.
    limit: str | None = None


class TimeoutError(ResourceLimitExceeded):
    """Raised when execution exceeds time limit."""

    def __init__(self, *args: object, partial_output: str = "") -> None:
        super().__init__(*args)
        # What the program printed before it was stopped, when the sandbox
        # could recover it (#130).
        self.partial_output = partial_output


class RecursionLimitError(ResourceLimitExceeded):
    """Raised when recursion limit is exceeded."""

    pass


class StepLimitExceeded(ResourceLimitExceeded):
    """Raised when the step budget is exhausted."""

    pass


def _validate_optional_positive_number(
    value: float | int | None,
    field_name: str,
) -> None:
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{field_name} must be a positive finite number or None")


def _validate_optional_positive_int(value: int | None, field_name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer or None")


def _validate_positive_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _validate_non_negative_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")


def _validate_bool(value: bool, field_name: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")


@dataclass
class SandboxConfig:
    """Configuration for sandbox execution."""

    # Time limit in seconds (None = no limit)
    timeout: float | None = 5.0

    # ProcessSandbox-only address-space limit in bytes (None = no limit).
    # On Darwin this is a growth budget above the trusted worker's pre-input
    # bootstrap baseline.
    max_memory_bytes: int | None = DEFAULT_PROCESS_MAX_MEMORY_BYTES

    # ProcessSandbox-only CPU time limit in seconds (None = no limit)
    max_cpu_time: float | None = None

    # ProcessSandbox-only maximum file size in bytes (0 = no file writing)
    max_file_size_bytes: int = 0

    # ProcessSandbox-only maximum number of processes/threads
    max_processes: int = 1

    # Maximum recursion depth
    max_recursion_depth: int = DEFAULT_MAX_RECURSION_DEPTH

    # Maximum output length (characters)
    max_output_length: int = 100000

    # Allow print statements (captured to buffer)
    allow_print: bool = True

    # Maximum number of interpreter steps (None = no cooperative step limit).
    # Applies only to the interpreter / thread-sandbox path. The
    # ProcessSandbox path does not step-meter compiled Python — it
    # relies on wall-clock, memory, collection-size, integer-bit, and
    # recursion bounds instead.
    max_steps: int | None = DEFAULT_INTERPRETER_MAX_STEPS

    # Maximum size for strings and lists (characters / elements)
    max_collection_size: int = 10_000_000

    # Maximum bit length for integer arithmetic results (~10,000 digits)
    max_integer_bits: int = 33_219

    # Strict mode: raise on any suspicious operation
    strict: bool = True

    # Compiler-generated Python needs selected runtime-prelude symbols
    # pre-injected when the sandbox strips the leading import block.
    #
    # SECURITY: enabling this relaxes the worker's AST validator
    # (blocked-attribute access, format/format_map calls, blocked-builtin
    # calls) on the assumption that the input is the Geno compiler's
    # output. Set to True *only* for compiler-emitted Python; there is
    # no structural proof that incoming code actually is.
    compiled_runtime_prelude: bool = False
    # Number of leading source lines trusted as compiler-emitted runtime
    # prelude when compiled_runtime_prelude is true.  Worker AST validation
    # still applies to all following generated program-body code.
    trusted_prelude_line_count: int = 0

    def __post_init__(self) -> None:
        _validate_optional_positive_number(self.timeout, "SandboxConfig.timeout")
        _validate_optional_positive_int(
            self.max_memory_bytes, "SandboxConfig.max_memory_bytes"
        )
        _validate_optional_positive_number(
            self.max_cpu_time, "SandboxConfig.max_cpu_time"
        )
        _validate_non_negative_int(
            self.max_file_size_bytes, "SandboxConfig.max_file_size_bytes"
        )
        _validate_positive_int(self.max_processes, "SandboxConfig.max_processes")
        _validate_positive_int(
            self.max_recursion_depth, "SandboxConfig.max_recursion_depth"
        )
        _validate_non_negative_int(
            self.max_output_length, "SandboxConfig.max_output_length"
        )
        _validate_bool(self.allow_print, "SandboxConfig.allow_print")
        _validate_optional_positive_int(self.max_steps, "SandboxConfig.max_steps")
        _validate_non_negative_int(
            self.max_collection_size, "SandboxConfig.max_collection_size"
        )
        _validate_positive_int(self.max_integer_bits, "SandboxConfig.max_integer_bits")
        _validate_bool(self.strict, "SandboxConfig.strict")
        _validate_bool(
            self.compiled_runtime_prelude,
            "SandboxConfig.compiled_runtime_prelude",
        )
        _validate_non_negative_int(
            self.trusted_prelude_line_count,
            "SandboxConfig.trusted_prelude_line_count",
        )


# =============================================================================
# Safe Builtins
# =============================================================================


def _safe_type(*args):
    """Restricted type() that cannot return or invoke a metaclass."""
    if len(args) == 1:
        result = type(args[0])
        if isinstance(result, type) and issubclass(result, type):
            raise SecurityViolation(
                "type() cannot expose a metaclass constructor in sandbox"
            )
        return result
    raise SecurityViolation(
        "type() with multiple arguments is not allowed in sandbox "
        "(class creation could bypass attribute access controls)"
    )


# These builtins are safe for sandboxed execution
SAFE_BUILTINS = {
    # Types
    "bool": bool,
    "int": int,
    "float": float,
    "str": str,
    "list": list,
    "dict": dict,
    "tuple": tuple,
    "set": set,
    "frozenset": frozenset,
    "type": _safe_type,
    # Type checking
    "isinstance": isinstance,
    "issubclass": issubclass,
    "callable": callable,
    # Iteration
    "range": range,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "reversed": reversed,
    "sorted": sorted,
    # Aggregation
    "len": len,
    "sum": sum,
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "all": all,
    "any": any,
    # String/repr
    "repr": repr,
    "ascii": ascii,
    "chr": chr,
    "ord": ord,
    # "format" deliberately excluded: format() calls __format__ which is
    # mostly safe, but keeping it out reduces the attack surface.  The
    # dangerous vector is str.format() / str.format_map() which perform
    # C-level attribute traversal (bypassing safe_getattr).
    # Math
    "divmod": divmod,
    # Boolean
    "True": True,
    "False": False,
    "None": None,
    # The `__eq__` that `@dataclass` generates returns NotImplemented when the
    # operands are different constructor classes, so comparing two variants of
    # one type (`Some(1) == None`) needs it.  It is an inert singleton.
    "NotImplemented": NotImplemented,
    # Exceptions (safe subset)
    "Exception": Exception,
    "ValueError": ValueError,
    "TypeError": TypeError,
    "IndexError": IndexError,
    "KeyError": KeyError,
    "RuntimeError": RuntimeError,
    "StopIteration": StopIteration,
    "AssertionError": AssertionError,
    "AttributeError": AttributeError,
    "ZeroDivisionError": ZeroDivisionError,
    "NameError": NameError,
    # Exception classes the runtime prelude names in `except` tuples and
    # `raise` statements.  Exception classes expose no host capability on
    # their own, and omitting them made the prelude raise NameError at the
    # point of use -- which `geno run` then swallowed silently.
    "OSError": OSError,
    "FileNotFoundError": FileNotFoundError,
    "OverflowError": OverflowError,
    "RecursionError": RecursionError,
    "ImportError": ImportError,
    "UnicodeError": UnicodeError,
    "UnicodeDecodeError": UnicodeDecodeError,
    "UnicodeEncodeError": UnicodeEncodeError,
    # Other safe operations
    "hash": hash,
    "iter": iter,
    "next": next,
    "slice": slice,
    # `super` is needed by the runtime prelude's own exception classes.
    # `id`, `object`, `bytes` and `pow` stay out by design -- see
    # BLOCKED_BUILTINS and TestSandboxConstantConsistency.  The prelude is
    # written to avoid them rather than the sandbox being widened to allow
    # them; test_worker_prelude_contract enforces that direction.
    "super": super,
    # __build_class__ deliberately excluded from SAFE_BUILTINS:
    # In non-strict mode, `class Foo: __getattribute__ = ...` bypasses
    # safe_getattr at the C level.  Only compile_and_exec injects it
    # into its own globals_dict for the runtime prelude.
}

# These builtins are explicitly BLOCKED
BLOCKED_BUILTINS = {
    # Code execution
    "eval",
    "exec",
    "compile",
    "__import__",
    # File operations
    "open",
    "input",
    # Dangerous introspection
    "globals",
    "locals",
    "vars",
    "dir",
    "setattr",
    "delattr",
    # Note: getattr and hasattr are replaced with safe versions, not blocked
    # Memory/object manipulation
    "memoryview",
    "bytearray",
    "bytes",
    # Other dangerous
    "breakpoint",
    "help",
    "license",
    "credits",
    "copyright",
    "quit",
    "exit",
}

# These modules are explicitly BLOCKED from import
BLOCKED_MODULES = {
    # System access
    "os",
    "sys",
    "subprocess",
    "shutil",
    "pathlib",
    "builtins",
    # Network
    "socket",
    "http",
    "urllib",
    "requests",
    "aiohttp",
    "ftplib",
    "smtplib",
    "poplib",
    "imaplib",
    "telnetlib",
    # Code execution
    "code",
    "codeop",
    "compileall",
    "py_compile",
    "importlib",
    "pkgutil",
    "modulefinder",
    # Process/threading
    "multiprocessing",
    "threading",
    "concurrent",
    "_thread",
    "queue",
    # File/IO
    # "io" deliberately excluded: it is in _SAFE_IMPORT_ALLOWLIST with
    # dangerous functions (open, FileIO, etc.) blocked by the module proxy
    # via _MODULE_BLOCKED_FUNCTIONS.  Listing it here causes a false
    # positive in strict-mode static validation.
    "tempfile",
    "fileinput",
    "linecache",
    "pickle",
    "shelve",
    "marshal",
    "dbm",
    # Dangerous stdlib
    "ctypes",
    "gc",
    "inspect",
    "traceback",
    "atexit",
    "signal",
    "resource",
    # Crypto C-extension library (large, hard-to-audit attack surface)
    "cryptography",
}

# Dangerous attribute names that could be used to escape the sandbox
BLOCKED_ATTRIBUTES = frozenset(
    {
        "__class__",
        "__bases__",
        "__mro__",
        "__subclasses__",
        "__globals__",
        "__code__",
        "__builtins__",
        "__dict__",
        "__self__",
        "__func__",
        "__closure__",
        "__annotations__",
        "__kwdefaults__",
        "__defaults__",
        "__module__",
        "__qualname__",
        "__wrapped__",
        "__init_subclass__",
        "__set_name__",
        "__getattribute__",
        "__subclasshook__",
        # str.format() and str.format_map() perform C-level attribute
        # traversal that bypasses safe_getattr.  Blocking them here
        # prevents getattr(str_obj, "format") from succeeding.
        "format",
        "format_map",
        "gi_frame",
        "gi_code",
        "cr_frame",
        "cr_code",
        "ag_frame",
        "ag_code",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_code",
        # Traceback/exception chain attributes — e.__traceback__ gives access
        # to frame objects (tb_frame → f_globals → sandbox internals).
        "__traceback__",
        "__cause__",
        "__context__",
        "__suppress_context__",
        "tb_frame",
        "tb_next",
        "tb_lineno",
    }
)


# Dunder attributes that are safe to access inside the sandbox.
# This single constant is the source of truth used by the thread sandbox,
# the module-level safe_getattr, and the process sandbox worker script.
SAFE_DUNDERS = frozenset(
    {
        "__init__",
        "__str__",
        "__repr__",
        "__eq__",
        "__hash__",
        "__len__",
        "__iter__",
        "__next__",
        "__getitem__",
        "__contains__",
        "__add__",
        "__sub__",
        "__mul__",
        "__truediv__",
        "__floordiv__",
        "__mod__",
        "__pow__",
        "__neg__",
        "__pos__",
        "__abs__",
        "__bool__",
        "__lt__",
        "__le__",
        "__gt__",
        "__ge__",
        "__ne__",
        "__call__",
        "__name__",
        "__doc__",
    }
)


def _create_blocked_function(name: str) -> Callable:
    """Create a function that raises SecurityViolation when called."""

    def blocked(*args: object, **kwargs: object) -> None:
        raise SecurityViolation(
            f"Blocked operation: {name}() is not allowed in sandbox"
        )

    blocked.__name__ = name
    blocked.__doc__ = f"BLOCKED: {name} is not available in sandboxed execution"
    return blocked


def _create_safe_print(config: SandboxConfig, output_buffer: list) -> Callable:
    """Create a sandboxed print function that captures output."""
    total_length = [0]  # Use list for mutable closure

    def safe_print(
        *args: object, sep: str = " ", end: str = "\n", **kwargs: object
    ) -> None:
        if not config.allow_print:
            raise SecurityViolation("print() is disabled in this sandbox")

        # Ignore file parameter
        if "file" in kwargs:
            raise SecurityViolation("print() with file parameter is not allowed")

        output = sep.join(str(arg) for arg in args) + end
        total_length[0] += len(output)

        if total_length[0] > config.max_output_length:
            raise ResourceLimitExceeded(
                f"Output limit exceeded ({config.max_output_length} characters)"
            )

        output_buffer.append(output)

    return safe_print


_SAFE_IMPORT_ALLOWLIST = {
    # "asyncio" deliberately excluded: exposes subprocess/networking via
    # asyncio.create_subprocess_exec and asyncio.open_connection.
    "csv",
    "dataclasses",
    "hashlib",
    "hmac",
    "io",
    "ipaddress",
    "json",
    "typing",
    "math",
    "secrets",
    "copy",
    "functools",
    "collections",
    "abc",
    # "types" deliberately excluded: types.CodeType + types.FunctionType allow
    # constructing arbitrary bytecode and functions with custom globals dicts,
    # enabling complete sandbox escape at the VM level.
    # "re" deliberately excluded: sandboxed compiled execution pre-injects
    # the runtime's private _re binding when needed, so user code never
    # needs to import re directly. Keeping it out prevents bypassing the
    # builtin-level ReDoS mitigations (pattern/text caps, nested quantifier
    # and backreference rejection).
    # "operator" deliberately excluded: operator.attrgetter / itemgetter /
    # methodcaller perform C-level attribute access that bypasses safe_getattr
    # and the _ModuleProxy, enabling class-hierarchy sandbox escapes.
    "itertools",
    "typing_extensions",
    "tomllib",
    "tomli",
}


# Functions on specific modules that are blocked due to denial-of-service
# risk (e.g. math.factorial on huge inputs runs at C level indefinitely).
_MODULE_BLOCKED_FUNCTIONS: dict[str, frozenset[str]] = {
    # These helpers perform caller-controlled class creation or real
    # getattr/setattr operations inside trusted stdlib code. In combination,
    # they can expose a function's globals through a public attribute.
    "dataclasses": frozenset({"make_dataclass", "replace"}),
    "functools": frozenset({"update_wrapper", "wraps"}),
    "math": frozenset({"factorial", "comb", "perm"}),
    "hashlib": frozenset({"scrypt", "pbkdf2_hmac"}),
    "io": frozenset(
        {
            "open",
            "open_code",
            "FileIO",
            "OpenWrapper",
            "BufferedReader",
            "BufferedWriter",
            "BufferedRandom",
            "BufferedRWPair",
            "RawIOBase",
            "BufferedIOBase",
        }
    ),
}

# Attributes on specific modules that are blocked because the returned
# objects can reach dangerous builtins (e.g. eval) through internal methods
# that bypass the sandbox's getattr wrapper.
_MODULE_BLOCKED_ATTRIBUTES: dict[str, frozenset[str]] = {
    "typing": frozenset(
        {
            "ForwardRef",  # _evaluate() calls real eval()
            "get_type_hints",  # evaluates string annotations via eval()
        }
    ),
    "typing_extensions": frozenset(
        {
            "ForwardRef",  # same as typing.ForwardRef; _evaluate() calls eval()
            "get_type_hints",  # evaluates string annotations via eval()
            "evaluate_forward_ref",  # calls typing._eval_type -> eval()
            "get_annotations",  # calls eval() on string annotations
        }
    ),
}


def _create_module_proxy(mod: Any, max_collection_size: int = 10_000_000) -> Any:
    """Wrap a module so attribute access is filtered even by C-level functions.

    ``operator.attrgetter`` and similar C helpers bypass the Python-level
    ``safe_getattr`` wrapper installed in the sandbox builtins.  By wrapping
    every imported module in a proxy whose ``__getattribute__`` enforces the
    same policy, we close that escape path.  The real module is captured by
    closure — not stored as an instance attribute — so sandbox code cannot
    reach it.
    """

    def _estimate_urlsafe_len(nbytes: int) -> int:
        return ((nbytes + 2) // 3) * 4

    def _wrap_shake_xof(obj: Any) -> Any:
        class _ShakeProxy:
            __slots__ = ()

            def __getattribute__(self, name: str) -> Any:
                if name in BLOCKED_ATTRIBUTES:
                    raise SecurityViolation(
                        f"Access to attribute '{name}' is not allowed in sandbox"
                    )
                if name.startswith("__") and name.endswith("__"):
                    if name not in SAFE_DUNDERS:
                        raise SecurityViolation(
                            f"Access to attribute '{name}' is not allowed in sandbox"
                        )
                elif name.startswith("_"):
                    raise SecurityViolation(
                        f"Access to private attribute '{name}' is not allowed in sandbox"
                    )
                value = getattr(obj, name)
                if name == "digest" and callable(value):

                    def guarded_digest(length: int, *args: Any, **kwargs: Any) -> Any:
                        if isinstance(length, int) and length > max_collection_size:
                            raise SecurityViolation(
                                "hashlib shake digest output exceeds sandbox "
                                "collection limit"
                            )
                        return value(length, *args, **kwargs)

                    return guarded_digest
                if name == "hexdigest" and callable(value):

                    def guarded_hexdigest(
                        length: int, *args: Any, **kwargs: Any
                    ) -> Any:
                        if isinstance(length, int) and length * 2 > max_collection_size:
                            raise SecurityViolation(
                                "hashlib shake hex output exceeds sandbox "
                                "collection limit"
                            )
                        return value(length, *args, **kwargs)

                    return guarded_hexdigest
                if name == "copy" and callable(value):

                    def guarded_copy(*args: Any, **kwargs: Any) -> Any:
                        return _wrap_shake_xof(value(*args, **kwargs))

                    return guarded_copy
                return value

            def __repr__(self) -> str:
                return "<sandboxed hashlib shake object>"

        return _ShakeProxy()

    def _sanitize_module_result(result: Any, seen: set[int] | None = None) -> Any:
        try:
            is_metaclass = isinstance(result, type) and issubclass(result, type)
        except TypeError:
            is_metaclass = False
        if is_metaclass:
            raise SecurityViolation("Module callable returned a metaclass constructor")
        if isinstance(result, _types.ModuleType):
            raise SecurityViolation("Module callable returned a raw module")

        containers = (dict, list, tuple, set, frozenset)
        if not isinstance(result, containers):
            return result
        seen = set() if seen is None else seen
        marker = id(result)
        if marker in seen:
            return result
        seen.add(marker)
        items = (
            (*result.keys(), *result.values()) if isinstance(result, dict) else result
        )
        for item in items:
            _sanitize_module_result(item, seen)
        return result

    def _wrap_module_callable(mod_name: str, attr_name: str, value: Any) -> Any:
        if mod_name == "secrets" and callable(value):
            if attr_name == "token_bytes":

                def guarded_token_bytes(*args: Any, **kwargs: Any) -> Any:
                    nbytes = args[0] if args else kwargs.get("nbytes", 32)
                    if nbytes is None:
                        nbytes = 32
                    if isinstance(nbytes, int) and nbytes > max_collection_size:
                        raise SecurityViolation(
                            "secrets.token_bytes output exceeds sandbox "
                            "collection limit"
                        )
                    return value(*args, **kwargs)

                return guarded_token_bytes
            if attr_name == "token_hex":

                def guarded_token_hex(*args: Any, **kwargs: Any) -> Any:
                    nbytes = args[0] if args else kwargs.get("nbytes", 32)
                    if nbytes is None:
                        nbytes = 32
                    if isinstance(nbytes, int) and nbytes * 2 > max_collection_size:
                        raise SecurityViolation(
                            "secrets.token_hex output exceeds sandbox collection limit"
                        )
                    return value(*args, **kwargs)

                return guarded_token_hex
            if attr_name == "token_urlsafe":

                def guarded_token_urlsafe(*args: Any, **kwargs: Any) -> Any:
                    nbytes = args[0] if args else kwargs.get("nbytes", 32)
                    if nbytes is None:
                        nbytes = 32
                    if (
                        isinstance(nbytes, int)
                        and _estimate_urlsafe_len(nbytes) > max_collection_size
                    ):
                        raise SecurityViolation(
                            "secrets.token_urlsafe output exceeds sandbox "
                            "collection limit"
                        )
                    return value(*args, **kwargs)

                return guarded_token_urlsafe
        if mod_name == "hashlib" and callable(value):
            if attr_name in {"shake_128", "shake_256"}:

                def guarded_shake_factory(*args: Any, **kwargs: Any) -> Any:
                    return _wrap_shake_xof(value(*args, **kwargs))

                return guarded_shake_factory
            if attr_name == "new":

                def guarded_new(*args: Any, **kwargs: Any) -> Any:
                    algorithm = args[0] if args else kwargs.get("name")
                    result = value(*args, **kwargs)
                    if isinstance(algorithm, str) and algorithm.lower() in {
                        "shake_128",
                        "shake_256",
                    }:
                        return _wrap_shake_xof(result)
                    return result

                return guarded_new
        callable_types = (
            _types.FunctionType,
            _types.BuiltinFunctionType,
            _types.MethodType,
            _types.BuiltinMethodType,
        )
        if isinstance(value, callable_types):

            def guarded_module_callable(*args: Any, **kwargs: Any) -> Any:
                return _sanitize_module_result(value(*args, **kwargs))

            return guarded_module_callable
        return _sanitize_module_result(value)

    class _ModuleProxy:
        __slots__ = ()

        def __getattribute__(self, name: str) -> Any:
            if name in BLOCKED_ATTRIBUTES:
                raise SecurityViolation(
                    f"Access to attribute '{name}' is not allowed in sandbox"
                )
            if name.startswith("__") and name.endswith("__"):
                if name not in SAFE_DUNDERS:
                    raise SecurityViolation(
                        f"Access to attribute '{name}' is not allowed in sandbox"
                    )
            elif name.startswith("_"):
                raise SecurityViolation(
                    f"Access to private attribute '{name}' is not allowed in sandbox"
                )
            mod_name = getattr(mod, "__name__", "")
            blocked_fns = _MODULE_BLOCKED_FUNCTIONS.get(mod_name, frozenset())
            if name in blocked_fns:
                raise SecurityViolation(
                    f"Access to '{mod_name}.{name}' is not allowed in sandbox"
                )
            blocked_attrs = _MODULE_BLOCKED_ATTRIBUTES.get(mod_name, frozenset())
            if name in blocked_attrs:
                raise SecurityViolation(
                    f"Access to '{mod_name}.{name}' is not allowed in sandbox"
                )
            value = getattr(mod, name)
            try:
                is_metaclass_constructor = isinstance(value, type) and issubclass(
                    value, type
                )
            except TypeError:
                is_metaclass_constructor = False
            if is_metaclass_constructor:
                raise SecurityViolation(
                    f"Access to metaclass constructor '{mod_name}.{name}' is not allowed"
                )
            # Block module-type attributes whose top-level package is not
            # in the import allowlist.  This prevents leaking raw modules
            # through attribute chains (e.g. typing.sys → raw sys).
            if isinstance(value, _types.ModuleType):
                top = getattr(value, "__name__", "").split(".")[0]
                if top not in _SAFE_IMPORT_ALLOWLIST:
                    raise SecurityViolation(
                        f"Access to module '{top}' via attribute "
                        f"is not allowed in sandbox"
                    )
                return _create_module_proxy(value, max_collection_size)
            return _wrap_module_callable(mod_name, name, value)

        def __repr__(self) -> str:
            mod_name = getattr(mod, "__name__", "?")
            return f"<sandboxed module '{mod_name}'>"

    return _ModuleProxy()


def _create_safe_import(max_collection_size: int = 10_000_000) -> Callable:
    """Create a restricted __import__ that only allows whitelisted modules.

    Python internals (e.g. ``@dataclass``, ``typing``) call ``__import__``
    implicitly.  A hard block breaks normal execution on some Python versions.
    This allows a curated set of safe stdlib modules while still preventing
    ``import os``, ``import subprocess``, etc.

    Returned modules are wrapped in a proxy that enforces attribute-access
    filtering even for C-level helpers like ``operator.attrgetter``.

    ``_pylong`` is CPython's own import, made in C for the arithmetic and text
    of large ints; it reads ``sys.modules``, so the caller here gets no module.
    """
    real_import = (
        __builtins__["__import__"]
        if isinstance(__builtins__, dict)
        else __builtins__.__import__
    )  # type: ignore[union-attr]

    def safe_import(
        name: str,
        globals: dict | None = None,
        locals: dict | None = None,
        fromlist: tuple = (),
        level: int = 0,
    ) -> object:
        top_level = name.split(".")[0]
        if top_level in _SAFE_IMPORT_ALLOWLIST:
            mod = real_import(name, globals, locals, fromlist, level)
            return _create_module_proxy(mod, max_collection_size)
        if name == "_pylong":
            real_import(name)
            return None
        if top_level in BLOCKED_MODULES:
            raise SecurityViolation(
                f"Blocked operation: import of '{name}' is not allowed in sandbox"
            )
        raise SecurityViolation(
            "Blocked operation: __import__() is not allowed in sandbox"
        )

    return safe_import


def create_safe_globals(config: SandboxConfig, output_buffer: list) -> dict:
    """Create a restricted globals dictionary for sandboxed execution."""
    builtins_dict: dict[str, Any] = {}
    safe_globals: dict[str, Any] = {
        "__builtins__": builtins_dict,
        "__name__": "__sandbox__",
        "__doc__": None,
    }

    # Add safe builtins
    for name, value in SAFE_BUILTINS.items():
        builtins_dict[name] = value

    # Add blocked builtins that raise errors
    for name in BLOCKED_BUILTINS:
        if name == "__import__":
            continue  # handled separately below
        builtins_dict[name] = _create_blocked_function(name)

    # Provide a whitelisted __import__ instead of blocking it entirely.
    # Python internals (e.g. @dataclass, typing) call __import__ implicitly
    # on some versions, so a hard block breaks normal execution.
    builtins_dict["__import__"] = _create_safe_import(config.max_collection_size)

    # Add safe print
    builtins_dict["print"] = _create_safe_print(config, output_buffer)

    # Add safe getattr/hasattr that block dangerous attribute access
    # These are created lazily after the safe_getattr function is defined
    builtins_dict["getattr"] = _create_safe_getattr_wrapper()
    builtins_dict["hasattr"] = _create_safe_hasattr_wrapper()

    return safe_globals


def _create_safe_getattr_wrapper() -> Callable:
    """Create a wrapper for safe_getattr that can be used as a builtin."""

    def wrapper(obj: Any, name: str, *default: Any) -> Any:
        if name in BLOCKED_ATTRIBUTES:
            raise SecurityViolation(
                f"Access to attribute '{name}' is not allowed in sandbox"
            )
        # Block dunder attributes except safe ones
        if name.startswith("__") and name.endswith("__"):
            if name not in SAFE_DUNDERS:
                raise SecurityViolation(
                    f"Access to attribute '{name}' is not allowed in sandbox"
                )
        # Block single underscore private attributes
        elif name.startswith("_"):
            raise SecurityViolation(
                f"Access to private attribute '{name}' is not allowed in sandbox"
            )
        if default:
            return getattr(obj, name, default[0])
        return getattr(obj, name)

    wrapper.__name__ = "getattr"
    wrapper.__doc__ = "Safe getattr that blocks dangerous attribute access"
    return wrapper


def _create_safe_hasattr_wrapper() -> Callable:
    """Create a wrapper for safe_hasattr that can be used as a builtin.

    Must mirror the access policy of _create_safe_getattr_wrapper:
    allow SAFE_DUNDERS, block other dunders and private attributes.
    """

    def wrapper(obj: Any, name: str) -> bool:
        if name in BLOCKED_ATTRIBUTES:
            return False
        if name.startswith("__") and name.endswith("__"):
            if name not in SAFE_DUNDERS:
                return False
        elif name.startswith("_"):
            return False
        return hasattr(obj, name)

    wrapper.__name__ = "hasattr"
    wrapper.__doc__ = "Safe hasattr that blocks dangerous attribute access"
    return wrapper


# =============================================================================
# Execution Context
# =============================================================================


class SandboxContext:
    """
    Context for sandboxed execution (thread-based).

    .. deprecated::
        For untrusted code, use :class:`ProcessSandbox` instead.
        ``SandboxContext`` uses a daemon thread that **cannot be killed** if
        it enters a tight loop, so the timeout is only cooperative.
        ``ProcessSandbox`` enforces hard timeouts via ``subprocess.kill()``.

    Usage:
        with SandboxContext(config) as ctx:
            result = ctx.execute(code, globals_dict)
            print(ctx.get_output())
    """

    def __init__(self, config: SandboxConfig | None = None):
        import warnings

        warnings.warn(
            "SandboxContext is deprecated; use ProcessSandbox instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        self.config = config or SandboxConfig()
        self.output_buffer: list[str] = []
        self._old_recursion_limit: int | None = None
        self._timed_out = False

    def __enter__(self) -> "SandboxContext":
        # Set recursion limit
        self._old_recursion_limit = sys.getrecursionlimit()
        # Each Geno call uses ~4-5 Python frames. This runs on the caller's
        # thread, so stay within what an ordinary C stack holds.
        sys.setrecursionlimit(
            min(self.config.max_recursion_depth * 6 + 100, INLINE_RECURSION_LIMIT)
        )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        # Restore recursion limit
        if self._old_recursion_limit is not None:
            sys.setrecursionlimit(self._old_recursion_limit)

        # Convert RecursionError to our custom error
        if exc_type is RecursionError:
            raise RecursionLimitError(
                f"Recursion limit exceeded (max {self.config.max_recursion_depth})"
            ) from exc_val

    def get_safe_globals(self) -> dict:
        """Get a safe globals dictionary for execution."""
        return create_safe_globals(self.config, self.output_buffer)

    def get_output(self) -> str:
        """Get captured output."""
        return "".join(self.output_buffer)

    def clear_output(self) -> None:
        """Clear the output buffer."""
        self.output_buffer.clear()

    def execute(self, code: str, extra_globals: dict | None = None) -> Any:
        """
        Execute code in the sandbox.

        Args:
            code: Python code to execute
            extra_globals: Additional globals to make available

        Returns:
            Result of execution (if any)

        Raises:
            SecurityViolation: If code attempts blocked operations or fails safety validation
            ResourceLimitExceeded: If resource limits are exceeded
            TimeoutError: If execution exceeds time limit
        """
        # Validate code safety BEFORE execution
        warnings = validate_code_safety(code)
        if warnings and self.config.strict:
            raise SecurityViolation(
                f"Code failed safety validation: {'; '.join(warnings)}"
            )

        # Unconditionally reject __getattribute__/__getattr__ in class defs.
        # These bypass safe_getattr at the C level — the same check the
        # process sandbox performs (lines 960-990).  This MUST run even in
        # non-strict mode because it defeats the primary sandbox boundary.
        _reject_dangerous_dunders(code)

        globals_dict = self.get_safe_globals()

        if extra_globals:
            # Only allow safe extras (no overriding builtins)
            for key, value in extra_globals.items():
                if key != "__builtins__":
                    globals_dict[key] = value

        # Execute with timeout if configured
        if self.config.timeout is not None:
            return self._execute_with_timeout(code, globals_dict)
        else:
            exec(code, globals_dict)  # nosec B102
            return globals_dict.get("__result__")

    def _execute_with_timeout(self, code: str, globals_dict: dict) -> Any:
        """Execute code with a timeout."""
        result: list = [None]
        exception: list = [None]

        def target() -> None:
            try:
                exec(code, globals_dict)  # nosec B102
                result[0] = globals_dict.get("__result__")
            except Exception as e:
                exception[0] = e

        thread = threading.Thread(target=target)
        thread.daemon = True
        thread.start()
        thread.join(timeout=self.config.timeout)

        if thread.is_alive():
            # Thread is still running - timeout occurred
            # Note: We can't actually kill the thread in Python,
            # but we can raise an error
            self._timed_out = True
            raise TimeoutError(
                f"Execution timed out after {self.config.timeout} seconds"
            )

        if exception[0] is not None:
            raise exception[0]

        return result[0]


# =============================================================================
# Process-based Sandbox (Hard Timeouts)
# =============================================================================


@dataclass
class ProcessSandboxConfig:
    """Configuration for process-based sandbox execution."""

    # Time limit in seconds (None = no limit)
    timeout: float | None = 5.0

    # Memory limit in bytes (POSIX rlimit / Windows Job, None = no limit).
    # On Darwin this is a growth budget above the trusted worker's pre-input
    # bootstrap baseline.
    max_memory_bytes: int | None = DEFAULT_PROCESS_MAX_MEMORY_BYTES

    # Maximum CPU time (POSIX rlimit / Windows Job, None = no limit)
    max_cpu_time: float | None = None

    # Maximum file size in bytes (POSIX only)
    max_file_size_bytes: int = 0  # 0 = no file writing

    # Maximum number of processes/threads (POSIX rlimit / Windows Job)
    max_processes: int = 1  # Only the main process

    # Strict mode: validate code statically before execution
    strict: bool = True

    # Maximum output length (characters) - prevents memory exhaustion
    max_output_length: int = 100000

    # Allow print statements (captured to buffer)
    allow_print: bool = True

    # Maximum collection (string / list) size — forwarded to the runtime
    max_collection_size: int = 10_000_000

    # Maximum bit length for integer arithmetic results (~10,000 digits).
    # Forwarded to the worker so compiled code's _safe_add/_safe_mul honor
    # the administrator-configured bound.
    max_integer_bits: int = 33_219

    # Maximum Geno call depth — forwarded to the worker's sys.setrecursionlimit
    # so compiled code hits Geno's limit before Python's default (~1000).
    max_recursion_depth: int = DEFAULT_MAX_RECURSION_DEPTH

    # Compiler-generated Python can opt into runtime-prelude symbol
    # injection after its leading import block is stripped.
    #
    # SECURITY: enabling this relaxes the worker's AST validator
    # (blocked-attribute access, format/format_map calls, blocked-builtin
    # calls) on the assumption that the input is the Geno compiler's
    # output. Set to True *only* for compiler-emitted Python.
    compiled_runtime_prelude: bool = False
    # Number of leading source lines trusted as compiler-emitted runtime
    # prelude when compiled_runtime_prelude is true.  Worker AST validation
    # still applies to all following generated program-body code.
    trusted_prelude_line_count: int = 0

    def __post_init__(self) -> None:
        _validate_optional_positive_number(self.timeout, "ProcessSandboxConfig.timeout")
        _validate_optional_positive_int(
            self.max_memory_bytes, "ProcessSandboxConfig.max_memory_bytes"
        )
        _validate_optional_positive_number(
            self.max_cpu_time, "ProcessSandboxConfig.max_cpu_time"
        )
        _validate_non_negative_int(
            self.max_file_size_bytes,
            "ProcessSandboxConfig.max_file_size_bytes",
        )
        _validate_positive_int(self.max_processes, "ProcessSandboxConfig.max_processes")
        _validate_bool(self.strict, "ProcessSandboxConfig.strict")
        _validate_non_negative_int(
            self.max_output_length, "ProcessSandboxConfig.max_output_length"
        )
        _validate_bool(self.allow_print, "ProcessSandboxConfig.allow_print")
        _validate_non_negative_int(
            self.max_collection_size,
            "ProcessSandboxConfig.max_collection_size",
        )
        _validate_positive_int(
            self.max_integer_bits, "ProcessSandboxConfig.max_integer_bits"
        )
        _validate_positive_int(
            self.max_recursion_depth,
            "ProcessSandboxConfig.max_recursion_depth",
        )
        _validate_bool(
            self.compiled_runtime_prelude,
            "ProcessSandboxConfig.compiled_runtime_prelude",
        )
        _validate_non_negative_int(
            self.trusted_prelude_line_count,
            "ProcessSandboxConfig.trusted_prelude_line_count",
        )


# Stdin framing marker for a precompiled runtime-prelude blob. The worker
# only interprets it when the parent-set sandbox config carries a
# prelude_blob_sha256, so program text starting with this marker cannot
# trigger blob handling on the plain-text path.
_PRELUDE_BLOB_HEADER = "#GENO-PRELUDE-BLOB"


@lru_cache(maxsize=4)
def _compiled_prelude_blob(prelude_text: str) -> tuple[bytes, str]:
    """Marshal blob and SHA-256 for a canonical runtime-prelude text.

    Memoized so long-lived parents (geno test/serve, the API) compile the
    ~4k-line prelude once per process. Only ever called with the package's
    own prelude text — callers anchor the split to an exact prefix match
    against that text, never to caller-supplied lengths (the P2 lesson).
    """
    import marshal

    code_obj = compile(prelude_text, "<geno-runtime-prelude>", "exec")
    blob = marshal.dumps(code_obj)
    return blob, hashlib.sha256(blob).hexdigest()


class ProcessSandbox:
    """
    Execute code in a subprocess with hard timeout enforcement.

    This provides stronger isolation than thread-based execution:
    - True timeout enforcement via process.kill()
    - Memory limits (POSIX rlimit / Windows Job)
    - CPU time limits (POSIX rlimit / Windows Job)
    - No shared state with parent process

    The tradeoff is higher overhead and serialization costs.
    """

    _PIPE_READ_CHUNK_SIZE = 8192
    _STDERR_RESULT_OVERHEAD = 4096
    # Reserved for a failure's mapped Geno stack, the error payload's `trace`
    # object (proposal 0018), whose serialized size the worker keeps within
    # runtime_report.TRACE_PAYLOAD_LIMIT; the message's share is unchanged.
    _STDERR_TRACE_OVERHEAD = 3072
    _STDERR_TRUNCATION_MARKER = "[stderr truncated by ProcessSandbox]"
    # The worker's own timer ends it when the parent died before its timeout.
    # It runs this much later, so a live parent's kill always comes first.
    _ORPHAN_GRACE_SECONDS = 2.0
    _MAX_ORPHAN_SECONDS = 10.0**8  # setitimer refuses much larger values

    def __init__(self, config: ProcessSandboxConfig | None = None):
        self.config = config or ProcessSandboxConfig()
        self.system = platform.system()
        # Capability named by the worker's authenticated denial tag on the
        # most recent run, if that run failed on a capability check.
        self.last_capability_denied: str | None = None
        # "memory" or "output", when the last run ended at that limit.
        self.last_limit: str | None = None
        # Variable named by the worker's environment-policy tag on the most
        # recent run, if an isolated `env` grant refused an unlisted name.
        self.last_env_policy_denied: str | None = None
        # The Geno failure location and bounded stack the worker mapped for
        # the most recent run's failure in compiled `main` (proposal 0018),
        # validated here; None when absent or malformed. `omitted_at` says
        # where the stack's elided frames lie when a budget moved it.
        self.last_failure_location: Any = None
        self.last_failure_stack: Any = None
        self.last_failure_omitted_at: int | None = None
        # The worker's own traceback, when the run asked for it
        # (`GENO_TRACEBACK=host`); never shown otherwise.
        self.last_worker_traceback: str | None = None

    @classmethod
    def _read_stream_bounded(
        cls, stream: Any, limit: int, *, keep_tail: bool
    ) -> tuple[str, bool]:
        chunks: list[str] = []
        kept_length = 0
        truncated = False

        while True:
            chunk = stream.read(cls._PIPE_READ_CHUNK_SIZE)
            if not chunk:
                break

            if limit <= 0:
                truncated = True
                continue

            if keep_tail:
                chunks.append(chunk)
                kept_length += len(chunk)
                if kept_length > limit:
                    truncated = True
                while kept_length > limit and chunks:
                    overflow = kept_length - limit
                    first = chunks[0]
                    if len(first) <= overflow:
                        chunks.pop(0)
                        kept_length -= len(first)
                    else:
                        chunks[0] = first[overflow:]
                        kept_length -= overflow
            else:
                remaining = limit - kept_length
                if remaining > 0:
                    chunks.append(chunk[:remaining])
                    kept_length += min(len(chunk), remaining)
                if len(chunk) > remaining:
                    truncated = True

        return "".join(chunks), truncated

    def _stderr_capture_limit(self) -> int:
        return (
            self.config.max_output_length
            + self._STDERR_RESULT_OVERHEAD
            + self._STDERR_TRACE_OVERHEAD
        )

    def _stderr_result_limit(self) -> int:
        """The largest success-result line the worker may emit (unchanged)."""
        return self.config.max_output_length + self._STDERR_RESULT_OVERHEAD

    @staticmethod
    def _worker_python_executable() -> str:
        """Return the real interpreter, never a Windows venv redirector."""
        if os.name != "nt":
            return sys.executable
        candidate = getattr(sys, "_base_executable", None)
        if not isinstance(candidate, str) or not candidate:
            raise SandboxError("Windows sandbox base interpreter is unavailable")
        try:
            resolved = Path(candidate).resolve(strict=True)
            base_root = Path(sys.base_prefix).resolve(strict=True)
            resolved.relative_to(base_root)
        except (OSError, ValueError) as exc:
            raise SandboxError("Windows sandbox base interpreter is untrusted") from exc
        if not resolved.is_file():
            raise SandboxError("Windows sandbox base interpreter is not a file")
        return str(resolved)

    @staticmethod
    def _worker_import_paths() -> tuple[str, ...]:
        """Return trusted venv package paths needed by the base interpreter."""
        if os.name != "nt" or sys.prefix == sys.base_prefix:
            return ()
        try:
            import site

            prefix = Path(sys.prefix).resolve(strict=True)
            candidates = site.getsitepackages()
        except (AttributeError, OSError):
            return ()

        trusted: list[str] = []
        for candidate in candidates:
            candidate_path = Path(candidate)
            try:
                resolved = candidate_path.resolve(strict=True)
                resolved.relative_to(prefix)
            except (OSError, ValueError):
                continue
            if candidate_path.is_symlink() or not resolved.is_dir():
                continue
            trusted.append(str(resolved))
        return tuple(dict.fromkeys(trusted))

    @staticmethod
    def _create_worker_command() -> list[str]:
        """Return a short bootstrap that reads the trusted worker from stdin."""
        bootstrap = (
            "import sys,base64,zlib;"
            "exec(zlib.decompress(base64.b85decode("
            "sys.stdin.buffer.readline().strip())))"
        )
        return [ProcessSandbox._worker_python_executable(), "-I", "-B", "-c", bootstrap]

    @staticmethod
    def _frame_worker_input(worker_script: str, code: str) -> str:
        """Put the compressed trusted worker before the untrusted stdin payload."""
        import base64
        import zlib

        encoded = base64.b85encode(
            zlib.compress(worker_script.encode("utf-8"), level=9)
        ).decode("ascii")
        return f"{encoded}\n{code}"

    def _create_windows_job(
        self,
        process: Any,
        *,
        redirector_overhead: int | None = None,
    ) -> Any | None:
        """Assign the blocked worker to a resource-limited Windows Job Object."""
        if self.system != "Windows":
            return None

        import ctypes
        from ctypes import wintypes

        ctypes_api: Any = ctypes

        class _LargeInteger(ctypes.Structure):
            _fields_ = [("QuadPart", ctypes.c_longlong)]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class _BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", _LargeInteger),
                ("PerJobUserTimeLimit", _LargeInteger),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInformation),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job_object_extended_limit_information = 9
        job_object_limit_process_time = 0x00000002
        job_object_limit_active_process = 0x00000008
        job_object_limit_job_memory = 0x00000200
        job_object_limit_kill_on_job_close = 0x00002000

        kernel32 = ctypes_api.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.HANDLE,
        ]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job_handle = None
        try:
            job_handle = kernel32.CreateJobObjectW(None, None)
            if not job_handle:
                raise ctypes_api.WinError(ctypes_api.get_last_error())

            info = _ExtendedLimitInformation()
            limit_flags = (
                job_object_limit_active_process | job_object_limit_kill_on_job_close
            )
            if redirector_overhead is None:
                # The base interpreter is the actual Job-assigned worker.
                redirector_overhead = 0
            info.BasicLimitInformation.ActiveProcessLimit = (
                self.config.max_processes + redirector_overhead
            )

            if self.config.max_memory_bytes is not None:
                limit_flags |= job_object_limit_job_memory
                info.JobMemoryLimit = self.config.max_memory_bytes

            if self.config.max_cpu_time is not None:
                limit_flags |= job_object_limit_process_time
                info.BasicLimitInformation.PerProcessUserTimeLimit.QuadPart = max(
                    1,
                    math.ceil(self.config.max_cpu_time * 10_000_000),
                )

            info.BasicLimitInformation.LimitFlags = limit_flags
            if not kernel32.SetInformationJobObject(
                job_handle,
                job_object_extended_limit_information,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                raise ctypes_api.WinError(ctypes_api.get_last_error())

            process_handle = wintypes.HANDLE(int(process._handle))
            if not kernel32.AssignProcessToJobObject(job_handle, process_handle):
                raise ctypes_api.WinError(ctypes_api.get_last_error())
            # Returning from inside the ownership try ensures an asynchronous
            # exception before RETURN_VALUE still closes the configured Job.
            return job_handle
        except BaseException:
            if job_handle:
                kernel32.CloseHandle(job_handle)
            raise

    def _close_windows_job(self, job_handle: Any | None) -> None:
        """Close the Job Object and terminate any surviving descendants."""
        if job_handle is None:
            return

        import ctypes
        from ctypes import wintypes

        ctypes_api: Any = ctypes

        kernel32 = ctypes_api.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        if not kernel32.CloseHandle(job_handle):
            raise ctypes_api.WinError(ctypes_api.get_last_error())

    @staticmethod
    def _waitid_supervision_available() -> bool:
        """Return whether POSIX wait-without-reap primitives are available."""
        required = ("waitid", "P_PID", "WEXITED", "WNOWAIT", "WNOHANG")
        return all(getattr(os, name, None) is not None for name in required)

    @staticmethod
    def _kqueue_supervision_available() -> bool:
        """Return whether BSD process-exit observation is available."""
        required = (
            "kqueue",
            "kevent",
            "KQ_FILTER_PROC",
            "KQ_EV_ADD",
            "KQ_EV_ENABLE",
            "KQ_NOTE_EXIT",
        )
        return all(getattr(select, name, None) is not None for name in required)

    @classmethod
    def _require_posix_worker_supervision(cls) -> None:
        """Fail closed when safe unreaped-exit supervision is unavailable."""
        if os.name != "posix":
            return
        if not callable(os.__dict__.get("killpg")) or not (
            cls._waitid_supervision_available() or cls._kqueue_supervision_available()
        ):
            raise SandboxError("Secure POSIX process-group supervision is unavailable")

    @classmethod
    def _create_posix_exit_observer(cls, process: subprocess.Popen[str]) -> Any | None:
        """Create a BSD kqueue observer when waitid(WNOWAIT) is unavailable."""
        if os.name != "posix" or cls._waitid_supervision_available():
            return None

        kqueue_factory = getattr(select, "kqueue", None)
        kevent_factory = getattr(select, "kevent", None)
        if not callable(kqueue_factory) or not callable(kevent_factory):
            raise SandboxError("Secure POSIX process-group supervision is unavailable")

        observer: Any | None = None
        select_api: Any = select
        try:
            observer = kqueue_factory()
            event = kevent_factory(
                process.pid,
                filter=select_api.KQ_FILTER_PROC,
                flags=(select_api.KQ_EV_ADD | select_api.KQ_EV_ENABLE),
                fflags=select_api.KQ_NOTE_EXIT,
            )
            observer.control([event], 0, 0)
        except (OSError, ValueError) as exc:
            try:
                if observer is not None:
                    observer.close()
            finally:
                raise SandboxError(
                    "Failed to initialize POSIX sandbox worker exit supervision"
                ) from exc
        except BaseException:
            try:
                if observer is not None:
                    observer.close()
            finally:
                raise
        return observer

    @staticmethod
    def _close_posix_exit_observer(observer: Any | None) -> None:
        """Close a platform-specific process-exit observer."""
        if observer is not None:
            observer.close()

    @staticmethod
    def _kill_posix_process_group(
        process: subprocess.Popen[str], *, leader_exit_observed: bool = False
    ) -> None:
        """Terminate the worker's isolated POSIX process group.

        Darwin reports ``EPERM`` when a process group contains only zombies.
        Accept that result only after an exit observer has confirmed the leader
        exited and a signal-0 probe confirms its unreaped zombie still owns the
        PID/PGID. All other group-termination failures remain fatal.
        """
        if os.name != "posix":
            return
        try:
            killpg = os.__dict__.get("killpg")
            if not callable(killpg):
                raise OSError("POSIX process-group termination is unavailable")
            killpg(process.pid, signal.__dict__["SIGKILL"])
        except ProcessLookupError:
            return
        except OSError as group_error:
            if (
                leader_exit_observed
                and platform.system() == "Darwin"
                and group_error.errno == errno.EPERM
            ):
                try:
                    # XNU deliberately reports success when signaling a zombie.
                    # Together with the exit event, this confirms the leader is
                    # still unreaped and its process-group ID cannot be reused.
                    os.kill(process.pid, 0)
                except OSError:
                    pass
                else:
                    return
            # Killing the leader is not equivalent to killing the group, but it
            # guarantees a failed group kill cannot leave the synchronous wait
            # blocked forever. Keep it unreaped while the lifecycle lock protects
            # PID/PGID ownership: Popen.kill() polls and can reap an exited child
            # before the timeout path retries group cleanup. Only the waiter may
            # reap it. Surface the infrastructure failure either way.
            try:
                os.kill(process.pid, signal.__dict__["SIGKILL"])
            except ProcessLookupError:
                pass
            except OSError as leader_error:
                raise SandboxError(
                    "Failed to terminate POSIX sandbox worker process group or leader"
                ) from leader_error
            raise SandboxError(
                "Failed to terminate POSIX sandbox worker process group"
            ) from group_error

    @staticmethod
    def _posix_worker_exit_observable(
        process: subprocess.Popen[str], observer: Any | None = None
    ) -> bool:
        """Return whether a POSIX leader exited without reaping its PID."""
        if ProcessSandbox._waitid_supervision_available():
            os_api: Any = os
            waitid = os_api.waitid
            p_pid = os_api.P_PID
            options = os_api.WEXITED | os_api.WNOWAIT | os_api.WNOHANG
            while True:
                try:
                    return waitid(p_pid, process.pid, options) is not None
                except InterruptedError:
                    continue
                except ChildProcessError as exc:
                    raise SandboxError(
                        "Lost POSIX sandbox worker state before timeout supervision"
                    ) from exc

        if observer is None:
            raise SandboxError("POSIX sandbox worker exit observer is unavailable")
        while True:
            try:
                return bool(observer.control(None, 1, 0))
            except InterruptedError:
                continue
            except (OSError, ValueError) as exc:
                raise SandboxError(
                    "Lost POSIX sandbox worker state before timeout supervision"
                ) from exc

    def _wait_for_worker_tree(
        self,
        process: subprocess.Popen[str],
        lifecycle_lock: Any,
        exit_observed: threading.Event,
        finished: threading.Event,
        posix_exit_observer: Any | None = None,
    ) -> int:
        """Wait for the worker while ensuring descendants cannot outlive it."""
        if os.name != "posix":
            returncode = process.wait()
            with lifecycle_lock:
                exit_observed.set()
                finished.set()
            return returncode

        # Keep the exited leader as a zombie until its process group has been
        # killed. This prevents its PID/process-group ID from being reused in
        # the interval between observing exit and terminating descendants.
        if self._waitid_supervision_available():
            os_api: Any = os
            waitid = os_api.waitid
            p_pid = os_api.P_PID
            options = os_api.WEXITED | os_api.WNOWAIT
            while True:
                try:
                    waitid(p_pid, process.pid, options)
                    break
                except InterruptedError:
                    continue
                except ChildProcessError as exc:
                    raise SandboxError(
                        "Lost POSIX sandbox worker state before process-group cleanup"
                    ) from exc
        else:
            if posix_exit_observer is None:
                raise SandboxError("POSIX sandbox worker exit observer is unavailable")
            while True:
                try:
                    if posix_exit_observer.control(None, 1, None):
                        break
                except InterruptedError:
                    continue
                except (OSError, ValueError) as exc:
                    raise SandboxError(
                        "Lost POSIX sandbox worker state before process-group cleanup"
                    ) from exc

        # The watchdog uses the same lock. Marking exit while the leader is
        # still unreaped closes the late-timer/reused-PGID race completely.
        termination_error: SandboxError | None = None
        with lifecycle_lock:
            exit_observed.set()
            try:
                self._kill_posix_process_group(process, leader_exit_observed=True)
            except SandboxError as exc:
                termination_error = exc
            try:
                returncode = process.wait()
            finally:
                finished.set()
        if termination_error is not None:
            raise termination_error
        return returncode

    def _posix_leader_exit_observed_after_failed_kill(
        self, process: subprocess.Popen[str], observer: Any | None
    ) -> bool:
        """Whether the leader's exit is observable right after a failed group kill.

        Checked a few times over at most a tenth of a second: a group kill
        that failed because the leader just exited means the exit event is
        already, or about to be, queued. A broken observer counts as not
        observed, so the original failure stands.
        """
        for attempt in range(5):
            try:
                if observer is None:
                    observed = self._posix_worker_exit_observable(process)
                else:
                    observed = self._posix_worker_exit_observable(process, observer)
            except SandboxError:
                return False
            if observed:
                return True
            if attempt < 4:
                time.sleep(0.02)
        return False

    def _terminate_worker_on_timeout(
        self,
        process: subprocess.Popen[str],
        lifecycle_lock: Any,
        exit_observed: threading.Event,
        finished: threading.Event,
        timed_out: threading.Event,
        termination_errors: list[SandboxError],
        posix_exit_observer: Any | None = None,
    ) -> None:
        """Terminate a live worker at its deadline without racing normal exit."""
        with lifecycle_lock:
            if exit_observed.is_set() or finished.is_set():
                return
            posix_exit_observable = False
            if os.name == "posix":
                try:
                    if posix_exit_observer is None:
                        posix_exit_observable = self._posix_worker_exit_observable(
                            process
                        )
                    else:
                        posix_exit_observable = self._posix_worker_exit_observable(
                            process, posix_exit_observer
                        )
                except SandboxError as exc:
                    # A broken exit observer must not disable the hard timeout.
                    # Record the infrastructure failure and kill fail-closed so
                    # the blocking waiter always wakes.
                    termination_errors.append(exc)
                    timed_out.set()
                    try:
                        self._kill_posix_process_group(process)
                    except SandboxError as termination_error:
                        termination_errors.append(termination_error)
                    return
            if posix_exit_observable:
                # The blocking waiter may have observed the leader but not yet
                # acquired this lock. Leave the zombie unreaped so its PGID
                # cannot be reused, clean descendants, and let that waiter reap.
                exit_observed.set()
                try:
                    self._kill_posix_process_group(process, leader_exit_observed=True)
                except SandboxError as exc:
                    termination_errors.append(exc)
                return
            if os.name != "posix" and process.poll() is not None:
                exit_observed.set()
                finished.set()
                return
            timed_out.set()
            try:
                if os.name == "posix":
                    try:
                        self._kill_posix_process_group(process)
                    except SandboxError:
                        # The leader can exit between the check above and the
                        # group kill, most often when the worker gives up on
                        # its cooperative deadline at the same moment. Darwin
                        # then reports EPERM for a group holding only its
                        # zombie. Accept that only once the exit is observed
                        # now, through the same zombie probe; every other
                        # failure stands.
                        if not self._posix_leader_exit_observed_after_failed_kill(
                            process, posix_exit_observer
                        ):
                            raise
                        self._kill_posix_process_group(
                            process, leader_exit_observed=True
                        )
                else:
                    process.kill()
            except ProcessLookupError:
                if os.name != "posix" and process.poll() is not None:
                    timed_out.clear()
                    exit_observed.set()
                    finished.set()
            except OSError as exc:
                termination_errors.append(
                    SandboxError("Failed to terminate sandbox worker at timeout")
                )
                termination_errors[-1].__cause__ = exc
            except SandboxError as exc:
                termination_errors.append(exc)

    def _run_worker(
        self,
        cmd: list[str],
        code: str,
        config_overrides: dict[str, Any] | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> tuple[int, str, str, bool]:
        """Run one supervised worker and return its exit status and output.

        *pass_fds* are extra descriptors the worker inherits, at the same
        numbers (POSIX only): an isolated run's program input handle when
        ``stdin`` is granted, and nothing otherwise. Every other descriptor
        but the three control pipes is closed in the worker.
        """
        if pass_fds and os.name != "posix":
            raise SandboxError("Inherited worker handles are supported on POSIX only")
        job_handle: Any | None = None
        stdout_thread: threading.Thread | None = None
        stderr_thread: threading.Thread | None = None
        watchdog: threading.Timer | None = None
        posix_wait_observer: Any | None = None
        posix_timeout_observer: Any | None = None
        lifecycle_lock = threading.Lock()
        exit_observed = threading.Event()
        finished = threading.Event()
        timed_out = threading.Event()
        termination_errors: list[SandboxError] = []
        # A reader that fails leaves its default capture fields behind, and an
        # empty stdout is indistinguishable from a program that printed
        # nothing. Readers record failures here so the supervisor can refuse
        # to report success, and report them on every other exit path (#254).
        reader_errors: dict[str, BaseException] = {}
        capture_error: SandboxError | None = None
        self._require_posix_worker_supervision()
        started_at = time.monotonic()
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._create_restricted_env(config_overrides),
            start_new_session=os.name == "posix",
            pass_fds=pass_fds,
        )

        try:
            if isinstance(process.stdout, io.TextIOWrapper):
                # Text mode would turn the program's "\r" and "\r\n" into "\n".
                process.stdout.reconfigure(newline="")
            if os.name == "posix":
                posix_wait_observer = self._create_posix_exit_observer(process)
                if self.config.timeout is not None:
                    posix_timeout_observer = self._create_posix_exit_observer(process)
            try:
                job_handle = self._create_windows_job(process)
            except OSError as exc:
                raise SandboxError(
                    "Failed to enforce Windows sandbox resource limits"
                ) from exc

            stdout_result: dict[str, str | bool] = {
                "text": "",
                "truncated": False,
            }
            stderr_result: dict[str, str | bool] = {
                "text": "",
                "truncated": False,
            }

            def reader(
                channel: str,
                pipe: Any,
                limit: int,
                keep_tail: bool,
                target: dict[str, str | bool],
            ) -> None:
                try:
                    text, truncated = self._read_stream_bounded(
                        pipe, limit, keep_tail=keep_tail
                    )
                    target["text"] = text
                    target["truncated"] = truncated
                except BaseException as exc:
                    reader_errors[channel] = exc
                finally:
                    try:
                        pipe.close()
                    except BaseException as exc:
                        reader_errors.setdefault(channel, exc)

            stdout_thread = threading.Thread(
                target=reader,
                args=(
                    "stdout",
                    process.stdout,
                    self.config.max_output_length,
                    False,
                    stdout_result,
                ),
                daemon=True,
            )
            stderr_thread = threading.Thread(
                target=reader,
                args=(
                    "stderr",
                    process.stderr,
                    self._stderr_capture_limit(),
                    True,
                    stderr_result,
                ),
                daemon=True,
            )
            stdout_thread.start()
            stderr_thread.start()

            # Popen.wait(timeout=...) polls with exponentially growing sleeps
            # (capped at 50 ms), adding up to ~50 ms of latency past the
            # worker's actual exit. A blocking wait wakes immediately; a
            # watchdog timer enforces the same hard timeout by killing the
            # worker. A None timeout means wait indefinitely.
            timeout = self.config.timeout
            if timeout is not None:
                remaining_timeout = max(
                    0.0,
                    timeout - (time.monotonic() - started_at),
                )
                watchdog = threading.Timer(
                    min(remaining_timeout, threading.TIMEOUT_MAX),
                    self._terminate_worker_on_timeout,
                    args=(
                        process,
                        lifecycle_lock,
                        exit_observed,
                        finished,
                        timed_out,
                        termination_errors,
                        posix_timeout_observer,
                    ),
                )
                watchdog.daemon = True
                watchdog.start()

            if process.stdin is not None:
                try:
                    process.stdin.write(code)
                    process.stdin.close()
                except BrokenPipeError:
                    pass

            returncode = self._wait_for_worker_tree(
                process,
                lifecycle_lock,
                exit_observed,
                finished,
                posix_wait_observer,
            )
            # On Windows, descendants can keep the inherited stdout/stderr
            # handles open after the leader exits. Close the kill-on-close Job
            # before joining readers so those descendants cannot outlive the
            # leader or defeat the wall-clock bound.
            windows_job_to_close = job_handle
            job_handle = None
            self._close_windows_job(windows_job_to_close)

            if termination_errors:
                raise termination_errors[0]
            if timeout is not None and timed_out.is_set():
                # The worker is gone, so its stdout reaches EOF; keep what it
                # printed before the kill (#130) unless a descendant still
                # holds the pipe open.
                stdout_thread.join(timeout=1.0)
                partial_stdout = (
                    "" if stdout_thread.is_alive() else str(stdout_result["text"])
                )
                timeout_error = subprocess.TimeoutExpired(
                    cmd, timeout, output=partial_stdout
                )
                # The timeout still wins, but a failed stdout capture is why
                # the partial output is empty: chain it so callers can tell
                # that apart from a program that printed nothing.
                timeout_error.__cause__ = reader_errors.get("stdout")
                raise timeout_error

            stdout_thread.join()
            stderr_thread.join()
            if reader_errors:
                capture_error = self._capture_failure(reader_errors)
                raise capture_error
            return (
                returncode,
                str(stdout_result["text"]),
                str(stderr_result["text"]),
                bool(stderr_result["truncated"]),
            )
        except BaseException as run_error:
            if watchdog is not None:
                watchdog.cancel()
            if reader_errors and run_error is not capture_error:
                # A timeout, termination failure or interruption takes
                # precedence, but must not erase a capture failure. Snapshot
                # before cleanup closes pipes under any reader still running.
                self._log_superseded_reader_errors(dict(reader_errors), run_error)
            cleanup_error: BaseException | None = None
            with lifecycle_lock:
                if not finished.is_set():
                    try:
                        if os.name == "posix":
                            self._kill_posix_process_group(process)
                        else:
                            process.kill()
                    except (OSError, SandboxError) as exc:
                        cleanup_error = exc
                    try:
                        process.wait()
                    except BaseException as exc:
                        if cleanup_error is None:
                            cleanup_error = exc
                    finally:
                        exit_observed.set()
                        finished.set()
            if job_handle is not None:
                windows_job_to_close = job_handle
                job_handle = None
                try:
                    self._close_windows_job(windows_job_to_close)
                except OSError as exc:
                    if cleanup_error is None:
                        cleanup_error = exc

            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError as exc:
                    if cleanup_error is None:
                        cleanup_error = exc

            for thread, pipe in (
                (stdout_thread, process.stdout),
                (stderr_thread, process.stderr),
            ):
                started_thread = (
                    thread if thread is not None and thread.ident is not None else None
                )
                if started_thread is not None:
                    started_thread.join(timeout=1.0)
                if pipe is not None and not pipe.closed:
                    try:
                        pipe.close()
                    except OSError as exc:
                        if cleanup_error is None:
                            cleanup_error = exc
                if started_thread is not None and started_thread.is_alive():
                    started_thread.join(timeout=1.0)

            if isinstance(cleanup_error, KeyboardInterrupt):
                # Ctrl+C came twice, as when `npm run` passes it on to a command
                # that the terminal interrupts too. The worker is killed.
                raise cleanup_error
            if cleanup_error is not None:
                raise SandboxError(
                    "Failed to terminate sandbox worker after interrupted execution"
                ) from cleanup_error
            raise
        finally:
            if watchdog is not None:
                watchdog.cancel()
            self._close_posix_exit_observer(posix_wait_observer)
            self._close_posix_exit_observer(posix_timeout_observer)
            self._close_windows_job(job_handle)

    @staticmethod
    def _capture_failure(reader_errors: Mapping[str, BaseException]) -> SandboxError:
        """Describe a failed stdout/stderr capture as a SandboxError.

        Raised after both readers are joined and the worker is reaped, so a
        success envelope on the surviving channel can never stand in for
        output that the parent failed to read.
        """
        channels = [name for name in ("stdout", "stderr") if name in reader_errors]
        details = "; ".join(
            f"{name}: {type(reader_errors[name]).__name__}: {reader_errors[name]}"
            for name in channels
        )
        error = SandboxError(
            f"Failed to capture sandbox worker {' and '.join(channels)} ({details})"
        )
        error.__cause__ = reader_errors[channels[0]]
        return error

    @staticmethod
    def _log_superseded_reader_errors(
        reader_errors: Mapping[str, BaseException], superseded_by: BaseException
    ) -> None:
        """Log capture failures that another run error took precedence over."""
        for name in ("stdout", "stderr"):
            error = reader_errors.get(name)
            if error is not None:
                logger.warning(
                    "Sandbox worker %s capture failed; reporting %s instead",
                    name,
                    type(superseded_by).__name__,
                    exc_info=(type(error), error, error.__traceback__),
                )

    def _format_truncated_stderr(self, stderr: str) -> str:
        limit = self._stderr_capture_limit()
        marker = f"{self._STDERR_TRUNCATION_MARKER}: kept last {limit} characters"
        return f"{marker}\n{stderr}" if stderr else marker

    def execute(self, code: str) -> tuple[Any, str, str | None]:
        """
        Execute code in a sandboxed subprocess.

        Args:
            code: Python code to execute

        Returns:
            Tuple of (result, output, error_message)
            - result: The value of __result__ if set, else None
            - output: Captured stdout
            - error_message: Error message if execution failed, else None

        Raises:
            TimeoutError: If execution exceeds time limit
            SecurityViolation: If code fails safety validation
            SandboxError: If the worker exits 0 without a parseable result
                (the result channel was lost — never silently reported as
                success), or if reading the worker's stdout or stderr failed
                (the message names the failed channel)
        """
        # Validate code safety first (if strict mode)
        if self.config.strict:
            warnings = validate_code_safety(code)
            if warnings:
                raise SecurityViolation(
                    f"Code failed safety validation: {'; '.join(warnings)}"
                )

        # Raw Python submitted through the public API never receives compiler
        # runtime globals or trusted text lines. Compiler output uses the
        # private, provenance-specific path below.
        config_overrides = {
            "compiled_runtime_prelude": False,
            "prelude_blob_sha256": None,
            "trusted_prelude_line_count": 0,
        }
        return self._execute_worker_payload(code, config_overrides)

    def _execute_compiler_output(
        self,
        code: str,
        capabilities: Collection[str] | None = None,
    ) -> tuple[Any, str, str | None]:
        """Execute code emitted by Geno's compiler.

        This internal path is deliberately separate from the public execute
        path: compiler runtime globals expose trusted implementation objects
        and must never be injected merely because a caller toggled a config
        flag. The exact canonical prelude is replaced by a hash-verified blob,
        and the worker validates every line of the generated program tail.
        """
        if not self.config.compiled_runtime_prelude:
            raise SandboxError("Compiler output requires compiled_runtime_prelude=True")
        payload, config_overrides = self._frame_prelude_blob(code)
        if config_overrides is None:
            raise SecurityViolation(
                "Compiler output does not start with the canonical runtime prelude"
            )
        config_overrides["runtime_capabilities"] = sorted(set(capabilities or ()))
        return self._execute_worker_payload(payload, config_overrides)

    def execute_geno_request(
        self,
        request: dict[str, Any],
        policy: "IsolatedRunPolicy | None" = None,
        *,
        host_traceback: bool = False,
    ) -> tuple[Any, str, str | None]:
        """Compile and execute one Geno CLI request in the supervised worker.

        *policy* is the run's trusted grant and host policy (proposal 0013);
        ``None`` means the default grant. It travels in the parent-set worker
        configuration, which the worker validates before reading the request.

        *host_traceback* (``GENO_TRACEBACK=host``) asks the worker for its own
        traceback of a failure in ``main``, kept as ``last_worker_traceback``
        for the caller to print after the Geno report (proposal 0018).

        A ``stdin`` grant's ``policy.stdin_fd`` is a duplicate of the caller's
        standard input made for this run (``isolated_host.with_program_stdin``).
        The worker inherits it at the same number, and this method owns the
        parent's copy: it is closed when the run ends, however it ends.
        """
        from .isolated_host import IsolatedRunPolicy

        pass_fds: tuple[int, ...] = ()
        if policy is not None and policy.stdin_fd is not None:
            pass_fds = (policy.stdin_fd,)
        try:
            if not self.config.compiled_runtime_prelude:
                raise SandboxError(
                    "Geno worker mode requires compiled_runtime_prelude=True"
                )
            if policy is None:
                policy = IsolatedRunPolicy.default()
            policy.validate()
            try:
                payload = json.dumps(request, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise SandboxError(
                    "Geno worker request is not JSON serializable"
                ) from exc
            overrides: dict[str, Any] = {
                "worker_mode": "geno_cli",
                "prelude_blob_sha256": None,
                "trusted_prelude_line_count": 0,
                "run_policy": policy.to_config(),
            }
            if host_traceback:
                overrides["debug"] = True
            return self._execute_worker_payload(payload, overrides, pass_fds=pass_fds)
        finally:
            for fd in pass_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def execute_python_benchmark(
        self, request: dict[str, Any]
    ) -> tuple[Any, str, str | None]:
        """Evaluate a generated Python benchmark in the supervised worker."""
        try:
            payload = json.dumps(request, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise SandboxError(
                "Python benchmark request is not JSON serializable"
            ) from exc
        if len(payload.encode("utf-8")) > 4 * 1024 * 1024:
            raise SandboxError("Python benchmark request exceeds the 4 MiB limit")
        return self._execute_worker_payload(
            payload,
            {
                "worker_mode": "python_benchmark",
                "compiled_runtime_prelude": False,
                "prelude_blob_sha256": None,
                "trusted_prelude_line_count": 0,
            },
        )

    def _execute_worker_payload(
        self,
        payload: str,
        config_overrides: dict[str, Any] | None,
        pass_fds: tuple[int, ...] = (),
    ) -> tuple[Any, str, str | None]:
        """Run and parse a framed worker payload under hard resource limits.

        *pass_fds* reach :meth:`_run_worker` unchanged (see there).
        """
        self.last_capability_denied = None
        self.last_limit = None
        self.last_env_policy_denied = None
        self.last_failure_location = None
        self.last_failure_stack = None
        self.last_failure_omitted_at = None
        self.last_worker_traceback = None
        # Keep the command line tiny on Windows. The trusted worker and payload
        # are framed separately on stdin; no untrusted text is persisted.
        worker_script = self._create_worker_script()
        cmd = self._create_worker_command()
        worker_input = self._frame_worker_input(worker_script, payload)

        try:
            returncode, stdout, stderr, stderr_truncated = self._run_worker(
                cmd, worker_input, config_overrides, pass_fds=pass_fds
            )

            limit_error = self._worker_limit_error(returncode, stdout)
            if limit_error is not None:
                return (None, stdout, limit_error)

            # Result JSON is written to stderr so program output cannot spoof it.
            stderr_lines = stderr.strip().split("\n") if stderr.strip() else []
            result_json = None
            for line in reversed(stderr_lines):
                if line.startswith("{"):
                    result_json = line
                    break

            parsed: dict[str, Any] | None = None
            if result_json is not None:
                try:
                    parsed = json.loads(result_json, parse_int=_parse_json_int)
                except (json.JSONDecodeError, ValueError):
                    parsed = None

            if parsed is not None:
                success = parsed.get("success", parsed.get("error") is None)
                if success and returncode != 0:
                    exit_error = (
                        stderr
                        or f"Sandbox worker exited with status {returncode} after writing a success envelope"
                    )
                    logger.error(
                        "Rejecting worker success after nonzero exit: %s", exit_error
                    )
                    return (None, stdout, exit_error)
                error = parsed.get("error")
                if not success and not error:
                    error = "Execution failed"
                denied_cap = parsed.get("capability")
                if (
                    not success
                    and parsed.get("error_type")
                    in {"capability_denied", "geno_frontend"}
                    and isinstance(denied_cap, str)
                ):
                    # A frontend failure carries the tag only when an example
                    # hit the interpreter's denial stub (proposal 0013).
                    self.last_capability_denied = denied_cap
                denied_env = parsed.get("env_name")
                if (
                    not success
                    and parsed.get("error_type")
                    in {"env_policy_denied", "geno_frontend"}
                    and isinstance(denied_env, str)
                ):
                    # Set only by the trusted env binding of an isolated run,
                    # in `main` or in an example (proposal 0013).
                    self.last_env_policy_denied = denied_env
                if not success:
                    self.last_limit = self._limit_in_envelope(parsed)
                    self._keep_failure_trace(parsed.get("trace"))
                worker_traceback = parsed.get("traceback")
                if not success and isinstance(worker_traceback, str):
                    self.last_worker_traceback = worker_traceback
                    if _sandbox_debug_enabled():
                        logger.error(
                            "Sandbox worker error: %s\n%s", error, worker_traceback
                        )
                return (
                    parsed.get("result"),
                    stdout,
                    error if not success else None,
                )

            if returncode != 0:
                error = stderr or (
                    f"Sandbox worker was killed by signal {-returncode}"
                    if returncode < 0
                    else "Execution failed"
                )
                if stderr_truncated:
                    error = self._format_truncated_stderr(error)
                return (None, stdout, error)

            detail = (
                "wrote no result JSON"
                if result_json is None
                else "wrote unparseable result JSON"
            )
            hint = (
                " (stderr exceeded the capture limit of "
                f"{self._stderr_capture_limit()} characters and was truncated;"
                " the serialized result may not have survived)"
                if stderr_truncated
                else ""
            )
            message = f"Sandbox worker exited 0 but {detail}{hint}"
            logger.error("%s; stderr tail: %r", message, stderr[-500:])
            raise SandboxError(message)

        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"Execution timed out after {self.config.timeout} seconds",
                partial_output=exc.output if isinstance(exc.output, str) else "",
            ) from exc

    def _worker_limit_error(self, returncode: int, stdout: str) -> str | None:
        """The error for a worker the kernel ended at one of its own limits.

        SIGXCPU is the soft CPU limit. SIGALRM is the worker's timer, which a
        live parent's kill normally precedes, so it is the same timeout.
        """
        if os.name != "posix":
            return None
        if returncode == -signal.__dict__["SIGALRM"]:
            raise TimeoutError(
                f"Execution timed out after {self.config.timeout} seconds",
                partial_output=stdout,
            )
        limit = self.config.max_cpu_time
        if limit is not None and returncode == -signal.__dict__["SIGXCPU"]:
            return (
                f"resource_limit: CPU time limit exceeded ({math.ceil(limit)} seconds)"
            )
        # A C stack that may not grow any further ends the worker like this.
        if (
            self.config.max_memory_bytes is not None
            and returncode == -signal.__dict__["SIGSEGV"]
        ):
            self.last_limit = "memory"
            return (
                "resource_limit: memory limit probably exceeded "
                f"(the sandbox worker was killed by signal {-returncode})"
            )
        return None

    @staticmethod
    def _limit_in_envelope(envelope: dict[str, Any]) -> str | None:
        """The limit that ended the run, from the worker's tags, not its text."""
        error_type = envelope.get("error_type")
        if error_type == "resource_limit":
            return "memory"
        if error_type == "result_too_large":
            return "output"
        limit = envelope.get("limit")
        return limit if limit in ("memory", "output") else None

    def _keep_failure_trace(self, trace: Any) -> None:
        """Validate and keep the worker's mapped Geno stack (proposal 0018).

        The object is untrusted: anything malformed is dropped whole, and
        the run then reports its message alone.
        """
        if trace is None:
            return
        from .runtime_report import decode_trace_payload

        decoded = decode_trace_payload(trace)
        if decoded is None:
            return
        (
            self.last_failure_location,
            self.last_failure_stack,
            self.last_failure_omitted_at,
        ) = decoded

    def _frame_prelude_blob(self, code: str) -> tuple[str, dict[str, Any] | None]:
        """Replace a canonical runtime-prelude prefix with a marshal blob.

        The split is anchored to the package's own prelude text: only an
        exact textual prefix match is substituted, so caller-supplied
        lengths (trusted_prelude_line_count) never decide what skips text
        validation. On substitution the worker receives only the program
        tail as text and validates ALL of it (trusted prefix count 0); the
        blob's SHA-256 travels in the parent-set config and is re-verified
        by the worker before unmarshalling. The internal compiler-output
        caller rejects any mismatch; the public raw-Python path never calls
        this method.
        """
        from .compiler import _stripped_runtime_prelude

        prelude_text = _stripped_runtime_prelude()
        if not prelude_text or not code.startswith(prelude_text):
            return code, None

        blob, blob_sha256 = _compiled_prelude_blob(prelude_text)
        encoded = base64.b64encode(blob).decode("ascii")
        tail = code[len(prelude_text) :]
        payload = f"{_PRELUDE_BLOB_HEADER} {len(encoded)}\n{encoded}\n{tail}"
        return payload, {
            "prelude_blob_sha256": blob_sha256,
            "trusted_prelude_line_count": 0,
        }

    # Static worker script -- all configuration is read from the
    # GENO_SANDBOX_CONFIG environment variable at startup.
    _WORKER_SCRIPT = r"""
import json
import os
import sys
import time

# The parent writes and reads these pipes as UTF-8, including on Windows.
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8", newline="\n")
sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")

# A Windows venv uses a redirector executable that can escape a Job Object
# before assignment. The parent launches the real base interpreter instead,
# then appends only validated venv package roots after the standard library.
for _trusted_import_path in _GENO_TRUSTED_IMPORT_PATHS:
    if _trusted_import_path not in sys.path:
        sys.path.append(_trusted_import_path)

def _truncate_worker_text(value, max_chars):
    text = str(value)
    if len(text) <= max_chars:
        return text
    if max_chars <= 0:
        return ""
    suffix = "... [truncated]"
    if max_chars <= len(suffix):
        return suffix[:max_chars]
    return text[: max_chars - len(suffix)] + suffix

def _emit_worker_error(error, error_type, extra=None):
    _payload = {
        "result": None,
        "success": False,
        "error": error,
        "error_type": error_type,
    }
    if extra:
        _payload.update(extra)
    sys.stderr.write(json.dumps(_payload) + '\n')

class _WorkerResultTooLarge(Exception):
    pass

def _worker_is_int_digit_limit_error(error):
    return isinstance(error, ValueError) and "integer string conversion" in str(error)

def _worker_min_int_digits(value):
    bits = abs(value).bit_length()
    if bits == 0:
        return 1
    return (bits - 1) * 3 // 10 + 1

def _worker_decimal_digits(value):
    # Under 1,000 bits (302 digits) is below CPython's lowest limit (640).
    if value.bit_length() < 1_000:
        return str(value)
    half = value.bit_length() * 3 // 20
    high, low = divmod(value, 10**half)
    return _worker_decimal_digits(high) + _worker_decimal_digits(low).zfill(half)

def _worker_int_text(value, limit=None):
    if limit is not None and _worker_min_int_digits(value) > limit:
        raise _WorkerResultTooLarge()
    try:
        text = str(value)
    except ValueError as err:
        if not _worker_is_int_digit_limit_error(err):
            raise
        if value < 0:
            text = "-" + _worker_decimal_digits(-value)
        else:
            text = _worker_decimal_digits(value)
    if limit is not None and len(text) > limit:
        raise _WorkerResultTooLarge()
    return text

def _worker_json_key(key, limit):
    if isinstance(key, str):
        return json.dumps(key)
    if isinstance(key, bool):
        return '"true"' if key else '"false"'
    if isinstance(key, int):
        return '"' + _worker_int_text(key, limit) + '"'
    if isinstance(key, float):
        import math as _math
        if _math.isnan(key) or _math.isinf(key):
            raise ValueError("Out of range float values are not JSON compliant")
        return json.dumps(json.dumps(key, allow_nan=False))
    if key is None:
        return '"null"'
    raise TypeError(f"keys must be str, int, float, bool or None, not {type(key).__name__}")

def _worker_json_chunks(obj, seen, limit):
    if obj is None:
        yield "null"
        return
    if isinstance(obj, bool):
        yield "true" if obj else "false"
        return
    if isinstance(obj, int):
        yield _worker_int_text(obj, limit)
        return
    if isinstance(obj, float):
        import math as _math
        if _math.isnan(obj) or _math.isinf(obj):
            raise ValueError("Out of range float values are not JSON compliant")
        yield json.dumps(obj, allow_nan=False)
        return
    if isinstance(obj, str):
        yield json.dumps(obj)
        return
    if isinstance(obj, (list, tuple)):
        obj_id = id(obj)
        if obj_id in seen:
            raise ValueError("Circular reference detected")
        seen.add(obj_id)
        try:
            yield "["
            for idx, item in enumerate(obj):
                if idx:
                    yield ", "
                yield from _worker_json_chunks(item, seen, limit)
            yield "]"
        finally:
            seen.remove(obj_id)
        return
    if isinstance(obj, dict):
        obj_id = id(obj)
        if obj_id in seen:
            raise ValueError("Circular reference detected")
        seen.add(obj_id)
        try:
            yield "{"
            for idx, (k, v) in enumerate(obj.items()):
                if idx:
                    yield ", "
                yield _worker_json_key(k, limit)
                yield ": "
                yield from _worker_json_chunks(v, seen, limit)
            yield "}"
        finally:
            seen.remove(obj_id)
        return
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

def _worker_json_dumps_under_limit(obj, limit):
    parts = []
    size = 0
    for chunk in _worker_json_chunks(obj, set(), limit):
        size += len(chunk)
        if limit is not None and size + 1 > limit:
            raise _WorkerResultTooLarge()
        parts.append(chunk)
    return "".join(parts)

def _worker_safe_repr(value, seen, budget):
    def _take(text):
        if budget is not None:
            budget[0] -= len(text)
            if budget[0] < 0:
                raise _WorkerResultTooLarge()
        return text

    if isinstance(value, bool):
        return _take("True" if value else "False")
    if isinstance(value, int):
        return _take(_worker_int_text(value, budget[0] if budget is not None else None))
    try:
        return _take(repr(value))
    except ValueError as err:
        if not _worker_is_int_digit_limit_error(err):
            raise
    obj_id = id(value)
    if obj_id in seen:
        return _take("...")
    seen.add(obj_id)
    try:
        if isinstance(value, (list, tuple, set)):
            if isinstance(value, set) and not value:
                return _take("set()")
            open_ch, close_ch = (
                ("[", "]")
                if isinstance(value, list)
                else ("(", ")")
                if isinstance(value, tuple)
                else ("{", "}")
            )
            parts = [_take(open_ch)]
            for idx, item in enumerate(value):
                if idx:
                    parts.append(_take(", "))
                parts.append(_worker_safe_repr(item, seen, budget))
            if isinstance(value, tuple) and len(value) == 1:
                parts.append(_take(","))
            parts.append(_take(close_ch))
            return "".join(parts)
        if isinstance(value, dict):
            parts = [_take("{")]
            for idx, (k, v) in enumerate(value.items()):
                if idx:
                    parts.append(_take(", "))
                parts.append(_worker_safe_repr(k, seen, budget))
                parts.append(_take(": "))
                parts.append(_worker_safe_repr(v, seen, budget))
            parts.append(_take("}"))
            return "".join(parts)
        import dataclasses as _dataclasses
        if _dataclasses.is_dataclass(value) and not isinstance(value, type):
            parts = [_take(type(value).__name__ + "(")]
            for idx, f in enumerate(_dataclasses.fields(value)):
                if idx:
                    parts.append(_take(", "))
                parts.append(_take(f.name + "="))
                parts.append(_worker_safe_repr(getattr(value, f.name), seen, budget))
            parts.append(_take(")"))
            return "".join(parts)
        return _take(f"<{type(value).__name__}>")
    finally:
        seen.remove(obj_id)

def _worker_safe_str(value, limit):
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int):
        return _worker_int_text(value, limit)
    try:
        return str(value)
    except ValueError as err:
        if not _worker_is_int_digit_limit_error(err):
            raise
    budget = [limit] if limit is not None else None
    return _worker_safe_repr(value, set(), budget)

def _worker_serialize_result(result, result_limit):
    limit = result_limit if result_limit > 0 else None
    envelope = {"result": result, "success": True, "error": None}
    try:
        return json.dumps(envelope, allow_nan=False)
    except (TypeError, ValueError) as exc:
        if _worker_is_int_digit_limit_error(exc):
            try:
                return _worker_json_dumps_under_limit(envelope, limit)
            except (TypeError, ValueError):
                pass
        return json.dumps(
            {"result": _worker_safe_str(result, limit), "success": True, "error": None}
        )

def _worker_rlimit_as_ceiling(requested_bytes):
    if sys.platform != "darwin":
        return requested_bytes
    if _GENO_TRUSTED_ROOT not in sys.path:
        sys.path.insert(0, _GENO_TRUSTED_ROOT)
    import resource as resource_module

    from geno._darwin_resource import rlimit_as_ceiling

    return rlimit_as_ceiling(requested_bytes, resource_module)

def _bind_lifetime_to_parent(parent_pid, wall_limit):
    # The parent's watchdog enforces the timeout, but a parent that is killed
    # cannot, and its signals never reach this worker's own session. On
    # Windows the Job Object ends with the parent's handle instead.
    if os.name != "posix":
        return
    import signal

    # The kernel must act on these two even if the caller ignored or blocked
    # them: SIGALRM is the timer below, SIGXCPU reports the CPU limit.
    _fatal = (signal.SIGALRM, signal.SIGXCPU)
    for _signum in _fatal:
        signal.signal(_signum, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, _fatal)
    if wall_limit > 0:
        signal.setitimer(signal.ITIMER_REAL, wall_limit)
    if sys.platform.startswith("linux"):
        try:
            import ctypes

            _PR_SET_PDEATHSIG = 1
            ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
        except (ImportError, OSError, AttributeError):
            pass  # The timer still bounds the worker.
    if os.getppid() != parent_pid:
        os._exit(1)  # The parent was gone before the request above.

def _fit_recursion_to_stack(frames):
    # Before Python 3.12 every Python frame may also spend C stack (up to
    # ~1 KiB), and this worker cannot start a thread with a larger one
    # (RLIMIT_NPROC). Linux grows the main-thread stack on demand up to
    # RLIMIT_STACK and keeps at least 128 MiB below it free, so raise the
    # soft limit there; elsewhere keep the recursion limit within the stack,
    # so a deep program fails with a recursion error instead of a crash.
    if sys.version_info >= (3, 12):
        return frames
    try:
        import resource as _stack_resource
    except ImportError:
        return min(frames, 3100)
    bytes_per_frame = 2048
    ceiling = 96 * 1024 * 1024
    unlimited = _stack_resource.RLIM_INFINITY
    soft, hard = _stack_resource.getrlimit(_stack_resource.RLIMIT_STACK)
    if sys.platform.startswith("linux"):
        target = min(frames * bytes_per_frame, ceiling)
        if hard != unlimited:
            target = min(target, hard)
        if soft != unlimited and soft < target:
            try:
                _stack_resource.setrlimit(
                    _stack_resource.RLIMIT_STACK, (target, hard)
                )
                soft = target
            except (ValueError, OSError):
                pass
    available = ceiling if soft == unlimited else min(soft, ceiling)
    return max(1000, min(frames, available // bytes_per_frame))

def main():
    # The run's one cooperative deadline starts here; the parent's hard kill,
    # measured from before launch, stays authoritative.
    _worker_started_at = time.monotonic()
    # Load configuration from environment variable
    config = json.loads(os.environ["GENO_SANDBOX_CONFIG"])
    _bind_lifetime_to_parent(config["parent_pid"], config["worker_wall_limit"])
    max_result_error = int(config.get("max_output_length", 100000))
    # Room for the message of an error, however small the output limit is.
    max_error_text = max(max_result_error, 120)

    # Load only parent-selected, trusted worker support before freezing the
    # Darwin VM baseline. Native/stdlib import mappings are not attacker
    # memory and vary substantially across macOS/Python builds. Request
    # parsing, source compilation, validation, and execution remain behind
    # the configured address-space growth budget below.
    _worker_mode = config.get("worker_mode")
    _is_geno_cli = _worker_mode == "geno_cli"
    if _worker_mode in {"python_benchmark", "geno_cli"}:
        if _GENO_TRUSTED_ROOT not in sys.path:
            sys.path.insert(0, _GENO_TRUSTED_ROOT)
    try:
        if _worker_mode == "python_benchmark":
            from benchmark.python_sandbox import (
                block_host_access as _block_host_access,
            )
            from benchmark.runner import (
                BenchmarkRunner as _BenchmarkRunner,
                _evaluation_result_to_worker_payload,
            )
            from benchmark.schema import Problem as _BenchmarkProblem
        elif _worker_mode == "geno_cli":
            from geno.cli.run import (
                _format_process_frontend_error,
                _preload_process_run_support,
                _prepare_process_run,
            )
            # The trusted reporter maps a failure in compiled `main`; the copy
            # in the program's namespace is never used (proposal 0018).
            from geno._runtime_support import (
                _geno_failure_report as _trusted_failure_report,
            )
            from geno.runtime_report import (
                encode_trace_payload as _encode_trace_payload,
            )
            from geno.isolated_host import (
                IsolatedRunClock as _IsolatedRunClock,
                IsolatedRunPolicy as _IsolatedRunPolicy,
                checked_prepared_host_state as _checked_prepared_host_state,
                frontend_error_tags as _frontend_error_tags,
                preload_isolated_capability_support as _preload_isolated_support,
            )
            from geno.compiler import (
                _stripped_runtime_prelude as _trusted_stripped_prelude,
            )
            _preload_process_run_support()
    except BaseException as exc:
        _detail = str(exc) or type(exc).__name__
        _emit_worker_error(
            "startup_error: failed to load trusted worker support: "
            + type(exc).__name__
            + ": "
            + _truncate_worker_text(_detail, max_error_text),
            "startup_error",
        )
        return

    # The isolated run's grant and host policy come only from the parent-set
    # configuration. Validate them before any untrusted input is read: a bad
    # grant or policy (process, serve, an unknown or not-yet-supported
    # capability, settings for an ungranted capability) runs nothing.
    _run_policy = None
    _geno_host_table = {}
    _geno_example_output_length = 0
    if _is_geno_cli:
        try:
            _run_policy = _IsolatedRunPolicy.from_config(config.get("run_policy"))
        except ValueError as exc:
            _emit_worker_error(
                "startup_error: invalid isolated run policy: "
                + _truncate_worker_text(str(exc), max_error_text),
                "startup_error",
            )
            sys.exit(1)
        # Only a validated grant's support joins the trusted baseline: the
        # HTTP client modules load here with `http` and never without it.
        try:
            _preload_isolated_support(_run_policy.capabilities)
        except BaseException as exc:
            _emit_worker_error(
                "startup_error: failed to load trusted worker support: "
                + type(exc).__name__,
                "startup_error",
            )
            sys.exit(1)

    # Probe Darwin's trusted bootstrap floor and install a temporary soft guard
    # before reading attacker-controlled stdin. The final hard ceiling is
    # applied later because Python 3.13 needs allocator headroom while reading
    # and validating the bounded request.
    memory_limit = config.get("max_memory_bytes", 0)
    try:
        memory_ceiling = (
            _worker_rlimit_as_ceiling(memory_limit) if memory_limit > 0 else 0
        )
    except (ImportError, ValueError, OSError) as exc:
        _emit_worker_error(
            f"startup_error: failed to prepare RLIMIT_AS: {exc}",
            "startup_error",
        )
        return

    # Read the code from stdin before tightening address-space limits. On
    # Darwin, memory consumed from this point onward counts against the
    # already-probed ceiling, so oversized pre-limit setup fails closed when
    # setrlimit runs.
    try:
        code = sys.stdin.read()
    except MemoryError:
        _emit_worker_error(
            "resource_limit: memory limit exceeded while reading sandbox input",
            "resource_limit",
        )
        sys.exit(1)

    # ---- Precompiled runtime-prelude blob (parent-framed) ----
    # Only interpreted when the parent-set config carries the blob's
    # SHA-256, so plain program text starting with the marker is inert.
    # The blob replaces the runtime-prelude TEXT prefix only; the program
    # tail stays text and goes through the full AST validation below with
    # no trusted prefix. Every framing or integrity failure is fatal —
    # nothing is executed on a mismatch.
    _prelude_blob_code = None
    _expected_blob_sha = config.get("prelude_blob_sha256")
    if _expected_blob_sha:
        import base64 as _b64
        import hashlib as _hashlib
        import marshal as _marshal

        def _blob_fail(detail):
            _emit_worker_error(
                "startup_error: prelude blob " + detail, "startup_error"
            )
            sys.exit(1)

        _hdr, _sep, _rest = code.partition("\n")
        _parts = _hdr.split()
        if not _sep or len(_parts) != 2 or _parts[0] != "#GENO-PRELUDE-BLOB":
            _blob_fail("framing is malformed")
        try:
            _blob_len = int(_parts[1])
        except ValueError:
            _blob_fail("length is malformed")
        if _blob_len <= 0 or len(_rest) < _blob_len + 1 or _rest[_blob_len] != "\n":
            _blob_fail("payload is truncated")
        try:
            _blob = _b64.b64decode(_rest[:_blob_len], validate=True)
        except (ValueError, TypeError):
            _blob_fail("payload is not valid base64")
        if _hashlib.sha256(_blob).hexdigest() != _expected_blob_sha:
            _blob_fail("failed integrity verification")
        try:
            _prelude_blob_code = _marshal.loads(_blob)
        except (ValueError, EOFError, TypeError):
            _blob_fail("could not be unmarshalled")
        code = _rest[_blob_len + 1:]

    # Set up non-memory resource limits (Linux/macOS)
    try:
        import resource

        def _try_setrlimit(which, soft, hard, name):
            # Resource limits are security boundaries. Never continue after a
            # requested limit fails to apply.
            try:
                resource.setrlimit(which, (soft, hard))
                return True
            except (ValueError, OSError) as exc:
                _emit_worker_error(
                    f"startup_error: failed to set {name}: {exc}",
                    "startup_error",
                )
                return False

        # CPU time limit. The soft limit sends SIGXCPU, which the parent can
        # tell from other kills, so the hard limit's SIGKILL must stay above
        # it and above the time that startup has used.
        cpu_limit = config.get("max_cpu_time", 0)
        if cpu_limit > 0:
            cpu_hard = max(cpu_limit, int(time.process_time()) + 1) + 1
            inherited_hard = resource.getrlimit(resource.RLIMIT_CPU)[1]
            if inherited_hard != resource.RLIM_INFINITY:
                cpu_hard = min(cpu_hard, inherited_hard)
            # SIGXCPU dumps core by default, which SIGKILL never did.
            if not _try_setrlimit(
                resource.RLIMIT_CORE, 0, 0, "RLIMIT_CORE"
            ) or not _try_setrlimit(
                resource.RLIMIT_CPU, cpu_limit, cpu_hard, "RLIMIT_CPU"
            ):
                sys.exit(1)

        # File size limit (prevent file creation). In an isolated `geno run`
        # it is the resolved per-file write limit: 0 without an fs grant, the
        # fs facade's limit with one (an OS backstop for the same number).
        file_limit = config.get("max_file_size_bytes", 0)
        if not _try_setrlimit(
            resource.RLIMIT_FSIZE, file_limit, file_limit, "RLIMIT_FSIZE"
        ):
            sys.exit(1)

        # Process limit - critical for preventing fork bombs.
        proc_limit = config.get("max_processes", 1)
        if not _try_setrlimit(
            resource.RLIMIT_NPROC, proc_limit, proc_limit, "RLIMIT_NPROC"
        ):
            sys.exit(1)
    except ImportError as exc:
        # Windows limits are installed by the parent before stdin is written.
        # Any other platform without resource support must fail closed.
        if os.name != "nt":
            _emit_worker_error(
                f"startup_error: resource module unavailable: {exc}",
                "startup_error",
            )
            sys.exit(1)

    # Generated Python benchmarks run in their own fresh interpreter. This
    # separates provider clients and API keys held by the experiment parent;
    # JSON is the only request/result channel.
    if _worker_mode == "python_benchmark":
        # Apply memory limits after trusted support import and before parsing
        # or evaluating benchmark code. Windows is already covered by the Job
        # Object assigned before stdin was written.
        try:
            import resource as _benchmark_resource

            if memory_ceiling > 0:
                try:
                    _benchmark_resource.setrlimit(
                        _benchmark_resource.RLIMIT_AS,
                        (memory_ceiling, memory_ceiling),
                    )
                except (ValueError, OSError) as exc:
                    _emit_worker_error(
                        f"startup_error: failed to set benchmark RLIMIT_AS: {exc}",
                        "startup_error",
                    )
                    return
        except ImportError as exc:
            if os.name != "nt":
                _emit_worker_error(
                    f"startup_error: resource module unavailable: {exc}",
                    "startup_error",
                )
                return

        try:
            _benchmark_request = json.loads(code)
            if not isinstance(_benchmark_request, dict):
                raise ValueError("request must be a JSON object")
            if set(_benchmark_request) != {
                "problem",
                "solution_code",
                "timeout_seconds",
            }:
                raise ValueError("request fields are invalid")
            if not isinstance(_benchmark_request["problem"], dict):
                raise ValueError("problem must be a JSON object")
            if not isinstance(_benchmark_request["solution_code"], str):
                raise ValueError("solution_code must be a string")
            _benchmark_timeout = _benchmark_request["timeout_seconds"]
            if (
                isinstance(_benchmark_timeout, bool)
                or not isinstance(_benchmark_timeout, (int, float))
                or _benchmark_timeout <= 0
            ):
                raise ValueError("timeout_seconds must be a positive number")
        except (json.JSONDecodeError, ValueError) as exc:
            _emit_worker_error(
                "startup_error: invalid Python benchmark request: " + str(exc),
                "startup_error",
            )
            return

        try:
            _benchmark_problem = _BenchmarkProblem.from_dict(
                _benchmark_request["problem"]
            )
            _benchmark_runner = _BenchmarkRunner(
                timeout_seconds=float(_benchmark_timeout),
                allow_unsafe_python_execution=True,
            )
            _block_host_access()
            _benchmark_result = _benchmark_runner._evaluate_python_in_process(
                _benchmark_problem,
                _benchmark_request["solution_code"],
                sandboxed=True,
            )
            _benchmark_payload = _evaluation_result_to_worker_payload(
                _benchmark_result
            )
            _benchmark_json = json.dumps(
                {
                    "result": _benchmark_payload,
                    "success": True,
                    "error": None,
                },
                allow_nan=False,
            )
            _benchmark_result_limit = int(
                config.get("stderr_result_limit", 0)
            )
            if (
                _benchmark_result_limit
                and len(_benchmark_json) + 1 > _benchmark_result_limit
            ):
                _emit_worker_error(
                    "result_too_large: serialized benchmark result exceeds "
                    "the sandbox result limit",
                    "result_too_large",
                )
                return
            sys.stderr.write(_benchmark_json + "\n")
            return
        except MemoryError:
            _emit_worker_error(
                "resource_limit: memory limit exceeded during Python benchmark",
                "resource_limit",
            )
            return
        except BaseException as exc:
            _detail = str(exc) or type(exc).__name__
            _emit_worker_error(
                "python_benchmark_error: "
                + type(exc).__name__
                + ": "
                + _truncate_worker_text(_detail, max_error_text),
                "python_benchmark_error",
            )
            return

    # Default Geno CLI mode performs every source-controlled phase in this
    # same supervised child. The parent sends only a bounded JSON request.
    if _worker_mode == "geno_cli":
        # Apply the address-space limit after trusted frontend import and
        # before parsing the request or reading project source. Windows is
        # already covered by the Job Object assigned before stdin was written.
        try:
            import resource as _frontend_resource

            if memory_ceiling > 0:
                try:
                    _frontend_resource.setrlimit(
                        _frontend_resource.RLIMIT_AS,
                        (memory_ceiling, memory_ceiling),
                    )
                except (ValueError, OSError) as exc:
                    _emit_worker_error(
                        f"startup_error: failed to set frontend RLIMIT_AS: {exc}",
                        "startup_error",
                    )
                    sys.exit(1)
        except ImportError as exc:
            if os.name != "nt":
                _emit_worker_error(
                    f"startup_error: resource module unavailable: {exc}",
                    "startup_error",
                )
                sys.exit(1)

        try:
            _geno_request = json.loads(code)
            if not isinstance(_geno_request, dict):
                raise ValueError("request must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            _emit_worker_error(
                "startup_error: invalid Geno worker request: " + str(exc),
                "startup_error",
            )
            sys.exit(1)

        try:
            _prepared = _prepare_process_run(
                _geno_request,
                _run_policy,
                _IsolatedRunClock(
                    _run_policy.deadline_seconds, started_at=_worker_started_at
                ),
                # The per-file write limit is RLIMIT_FSIZE's, set above; an
                # fs grant's facade enforces it on every platform.
                max_file_size_bytes=config.get("max_file_size_bytes", 0),
            )
        except MemoryError:
            raise
        except BaseException as exc:
            try:
                _filename = _geno_request.get("filename", "<input>")
                # A runtime report is fitted into the budget so that its
                # final message line survives (proposal 0018); other text is
                # cut at its tail below, as before.
                _formatted = _format_process_frontend_error(
                    _filename, exc, limit=max_error_text
                )
            except BaseException:
                _formatted = (
                    "Compiler Error: the isolated frontend failed safely "
                    f"({type(exc).__name__})"
                )
            try:
                # Only the interpreter's own denial stub tags an example's
                # failure; the parent's rerun hint relies on nothing else.
                _frontend_tags = _frontend_error_tags(exc)
            except BaseException:
                _frontend_tags = {}
            _emit_worker_error(
                "\x1eGENO_FRONTEND\x1e"
                + _truncate_worker_text(_formatted, max_error_text),
                "geno_frontend",
                _frontend_tags,
            )
            sys.exit(1)

        if (
            not isinstance(_prepared, dict)
            or not isinstance(_prepared.get("python_code"), str)
            or not isinstance(_prepared.get("trusted_prelude_line_count"), int)
            or not isinstance(_prepared.get("runtime_capabilities"), list)
            or any(
                not isinstance(_capability, str)
                for _capability in _prepared.get("runtime_capabilities", [])
            )
            or _prepared["trusted_prelude_line_count"] <= 0
        ):
            _emit_worker_error(
                "startup_error: isolated frontend returned an invalid payload",
                "startup_error",
            )
            sys.exit(1)
        try:
            (
                _geno_host_table,
                _geno_example_output_length,
            ) = _checked_prepared_host_state(_prepared, _run_policy)
        except ValueError as exc:
            _emit_worker_error(
                "startup_error: isolated frontend returned invalid host state: "
                + str(exc),
                "startup_error",
            )
            sys.exit(1)
        code = _prepared["python_code"]
        config["trusted_prelude_line_count"] = _prepared[
            "trusted_prelude_line_count"
        ]
        # Mirror _frame_prelude_blob: when the compiled output starts with the
        # exact canonical prelude from the trusted package, compile it directly
        # without materializing ~8.6k lines of Python AST nodes, and validate
        # 100% of the tail with trusted_prelude_line_count = 0.
        _canonical_prelude = _trusted_stripped_prelude()
        if (
            _prelude_blob_code is None
            and _canonical_prelude
            and code.startswith(_canonical_prelude)
        ):
            _prelude_blob_code = compile(
                _canonical_prelude, "<geno-runtime-prelude>", "exec"
            )
            code = code[len(_canonical_prelude):]
            config["trusted_prelude_line_count"] = 0

        config["runtime_capabilities"] = _prepared["runtime_capabilities"]

    # ---- Worker-side AST validation (runs unconditionally) ----
    # This runs even when strict=False in the parent process, closing the
    # TOCTOU gap where the parent's static validator is skipped but the
    # worker exec()s arbitrary code.  It is a subset of validate_code_safety
    # plus the dangerous-dunder class body check.
    import ast as _ast

    _WORKER_DANGEROUS_DUNDERS = set(config.get("dangerous_dunders", []))
    _WORKER_BLOCKED_ATTRS = set(config.get("blocked_attrs", []))
    _WORKER_BLOCKED_BUILTINS = set(
        config.get("worker_ast_blocked_builtins", [])
    )
    _WORKER_FORMAT_METHODS = set(config.get("format_methods", []))
    _WORKER_SAFE_DUNDERS = set(config.get("safe_dunders", []))
    _WORKER_COMPILED_INTERNAL_NAMES = (
        set(config.get("worker_compiled_internal_names", []))
        if config.get("compiled_runtime_prelude", False)
        else set()
    )
    _TRUSTED_PRELUDE_LINE_COUNT = (
        int(config.get("trusted_prelude_line_count", 0))
        if config.get("worker_mode") == "geno_cli"
        else 0
    )

    def _worker_fail(msg):
        sys.stderr.write(json.dumps({
            "result": None, "success": False, "error": msg,
        }) + '\n')
        sys.exit(1)

    def _worker_in_trusted_prelude(node):
        end_lineno = getattr(node, "end_lineno", None)
        return (
            end_lineno is not None
            and getattr(node, "lineno", 0) <= _TRUSTED_PRELUDE_LINE_COUNT
            and end_lineno <= _TRUSTED_PRELUDE_LINE_COUNT
        )

    try:
        _tree = _ast.parse(code)
        for _node in _ast.walk(_tree):
            # 1. Dangerous dunders in class bodies. This runs on ALL nodes,
            # including the trusted prelude prefix: it is the guard against
            # C-level attribute-access bypass (custom __getattribute__), so
            # it must not be skipped on the strength of a caller-supplied
            # trusted_prelude_line_count.
            if isinstance(_node, _ast.ClassDef):
                for _child in _ast.walk(_node):
                    _dangerous_name = None
                    if isinstance(_child, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                        if _child.name in _WORKER_DANGEROUS_DUNDERS:
                            _dangerous_name = _child.name
                    elif isinstance(_child, _ast.Assign):
                        for _t in _child.targets:
                            if isinstance(_t, _ast.Name) and _t.id in _WORKER_DANGEROUS_DUNDERS:
                                _dangerous_name = _t.id
                    elif isinstance(_child, _ast.AnnAssign) and isinstance(_child.target, _ast.Name):
                        if _child.target.id in _WORKER_DANGEROUS_DUNDERS:
                            _dangerous_name = _child.target.id
                    if _dangerous_name:
                        _worker_fail(
                            f"Class '{_node.name}' defines {_dangerous_name} "
                            f"which is not allowed (bypasses sandbox attribute controls)"
                        )

            # Checks 2-4 only skip the trusted generated runtime support
            # prefix.  Compiled program-body code is validated even when
            # runtime-prelude globals are injected.
            if not _worker_in_trusted_prelude(_node):
                # Raw host dependencies are available only so canonical
                # prelude functions can use them. Generated program tails
                # must call guarded prelude helpers, never these bindings.
                if (
                    isinstance(_node, _ast.Name)
                    and _node.id in _WORKER_COMPILED_INTERNAL_NAMES
                ):
                    _worker_fail(f"Access to compiler runtime internal '{_node.id}' is not allowed")
                # Binding forms that are not Name nodes must not shadow them
                # either: a tail redefining a prelude helper (such as the
                # isolated run's host channel) would replace it for the
                # trusted prelude functions that call it.
                _bound_names = ()
                if isinstance(
                    _node,
                    (
                        _ast.FunctionDef,
                        _ast.AsyncFunctionDef,
                        _ast.ClassDef,
                        _ast.ExceptHandler,
                        _ast.MatchAs,
                        _ast.MatchStar,
                    ),
                ):
                    _bound_names = (_node.name,)
                elif isinstance(_node, _ast.arg):
                    _bound_names = (_node.arg,)
                elif isinstance(_node, _ast.alias):
                    # `import m as NAME`, `import NAME.sub` and
                    # `from m import NAME` bind NAME. A wildcard import binds
                    # names no check here can see, so compiled code has none.
                    if _node.name == "*" and _WORKER_COMPILED_INTERNAL_NAMES:
                        _worker_fail("Wildcard import is not allowed in compiled code")
                    _bound_names = (_node.asname or _node.name.split(".", 1)[0],)
                elif isinstance(_node, _ast.MatchMapping):
                    _bound_names = (_node.rest,)
                elif isinstance(_node, (_ast.Global, _ast.Nonlocal)):
                    _bound_names = tuple(_node.names)
                for _bound_name in _bound_names:
                    if _bound_name in _WORKER_COMPILED_INTERNAL_NAMES:
                        _worker_fail(f"Access to compiler runtime internal '{_bound_name}' is not allowed")
                # 2. Direct attribute access to blocked names (. operator)
                if isinstance(_node, _ast.Attribute):
                    if _node.attr in _WORKER_BLOCKED_ATTRS:
                        _worker_fail(
                            f"Access to attribute '{_node.attr}' is not allowed in sandbox"
                        )
                    if _node.attr.startswith('__') and _node.attr.endswith('__'):
                        if _node.attr not in _WORKER_SAFE_DUNDERS:
                            _worker_fail(
                                f"Access to attribute '{_node.attr}' is not allowed in sandbox"
                            )
                    elif _node.attr.startswith('_'):
                        _worker_fail(
                            f"Access to private attribute '{_node.attr}' is not allowed in sandbox"
                        )

                # 3. str.format() / str.format_map() calls
                if isinstance(_node, _ast.Call) and isinstance(_node.func, _ast.Attribute):
                    if _node.func.attr in _WORKER_FORMAT_METHODS:
                        _worker_fail(
                            f"str.{_node.func.attr}() can bypass sandbox attribute "
                            f"restrictions via format spec traversal"
                        )

                # 4. Blocked builtin calls
                if isinstance(_node, _ast.Call) and isinstance(_node.func, _ast.Name):
                    if _node.func.id in _WORKER_BLOCKED_BUILTINS:
                        _worker_fail(f"Blocked operation: {_node.func.id}() is not allowed in sandbox")

            # Note: import checking is deliberately omitted here.
            # Compiled Geno code contains lazy imports inside function
            # bodies (e.g. from http.server import ...) that are
            # capability-gated and never called unless granted.  The
            # worker's safe_import blocks unauthorized imports at runtime.

    except SyntaxError as _exc:
        _worker_fail(f"Invalid Python syntax: {_exc}")

    # Create sandbox globals
    import builtins
    _REAL_IMPORT = builtins.__import__
    safe_builtins = {}
    safe_names = set(config.get("safe_builtins", [
        'bool', 'int', 'float', 'str', 'list', 'dict', 'tuple', 'set',
        'frozenset', 'isinstance', 'issubclass', 'callable',
        'range', 'enumerate', 'zip', 'map', 'filter', 'reversed', 'sorted',
        'len', 'sum', 'min', 'max', 'abs', 'round', 'all', 'any',
        'repr', 'ascii', 'chr', 'ord', 'divmod',
        'True', 'False', 'None',
        'Exception', 'ValueError', 'TypeError', 'IndexError', 'KeyError',
        'RuntimeError', 'StopIteration', 'AssertionError', 'AttributeError',
        'ZeroDivisionError', 'NameError', 'hash', 'iter', 'next', 'slice', 'print',
    ]))
    for name in safe_names:
        if hasattr(builtins, name):
            safe_builtins[name] = getattr(builtins, name)

    # Restricted type(): only single-arg form allowed (type query).
    # Three-arg form creates classes with custom __getattribute__
    # that bypass safe_getattr at the C level.
    def safe_type(*args):
        if len(args) == 1:
            result = type(args[0])
            if isinstance(result, type) and issubclass(result, type):
                raise RuntimeError(
                    "type() cannot expose a metaclass constructor in sandbox"
                )
            return result
        raise RuntimeError(
            "type() with multiple arguments is not allowed in sandbox"
        )
    safe_builtins['type'] = safe_type

    # Safe getattr/hasattr (defined early so module proxy can use them)
    blocked_attrs = set(config.get("blocked_attrs", []))
    safe_dunders = set(config.get("safe_dunders", []))

    # Module proxy: wraps imported modules so attribute access is filtered
    # even by C-level functions that bypass safe_getattr.
    _MODULE_BLOCKED_FUNCTIONS = {
        module: set(names)
        for module, names in config["module_blocked_functions"].items()
    }
    _MODULE_BLOCKED_ATTRIBUTES = {
        module: set(names)
        for module, names in config["module_blocked_attributes"].items()
    }
    _WORKER_SAFE_MODULES = set(config.get("safe_import_allowlist", [
        'csv', 'dataclasses', 'hashlib', 'hmac', 'io',
        'ipaddress', 'json', 'typing', 'math',
        'secrets', 'copy', 'functools',
        'collections', 'abc', 'itertools', 'typing_extensions',
        'tomllib', 'tomli',
    ]))
    def _estimate_urlsafe_len(nbytes):
        return ((nbytes + 2) // 3) * 4

    def _sanitize_module_result(result, seen=None):
        import types as _types
        try:
            is_metaclass = isinstance(result, type) and issubclass(result, type)
        except TypeError:
            is_metaclass = False
        if is_metaclass:
            raise RuntimeError("Module callable returned a metaclass constructor")
        if isinstance(result, _types.ModuleType):
            raise RuntimeError("Module callable returned a raw module")
        if not isinstance(result, (dict, list, tuple, set, frozenset)):
            return result
        seen = set() if seen is None else seen
        marker = id(result)
        if marker in seen:
            return result
        seen.add(marker)
        items = (
            tuple(result.keys()) + tuple(result.values())
            if isinstance(result, dict)
            else result
        )
        for item in items:
            _sanitize_module_result(item, seen)
        return result

    def _wrap_shake_xof(obj):
        class _ShakeProxy:
            __slots__ = ()
            def __getattribute__(self, name):
                if name in blocked_attrs:
                    raise RuntimeError(f"Access to '{name}' not allowed")
                if name.startswith('__') and name.endswith('__'):
                    if name not in safe_dunders:
                        raise RuntimeError(f"Access to '{name}' not allowed")
                elif name.startswith('_'):
                    raise RuntimeError(f"Access to '{name}' not allowed")
                value = getattr(obj, name)
                if name == 'digest' and callable(value):
                    def guarded_digest(length, *args, **kwargs):
                        if isinstance(length, int) and length > max_coll:
                            raise RuntimeError(
                                'hashlib shake digest output exceeds sandbox '
                                'collection limit'
                            )
                        return value(length, *args, **kwargs)
                    return guarded_digest
                if name == 'hexdigest' and callable(value):
                    def guarded_hexdigest(length, *args, **kwargs):
                        if isinstance(length, int) and length * 2 > max_coll:
                            raise RuntimeError(
                                'hashlib shake hex output exceeds sandbox '
                                'collection limit'
                            )
                        return value(length, *args, **kwargs)
                    return guarded_hexdigest
                if name == 'copy' and callable(value):
                    def guarded_copy(*args, **kwargs):
                        return _wrap_shake_xof(value(*args, **kwargs))
                    return guarded_copy
                return value
            def __repr__(self):
                return '<sandboxed hashlib shake object>'
        return _ShakeProxy()

    def _wrap_module_callable(mod_name, attr_name, value):
        if mod_name == 'secrets' and callable(value):
            if attr_name == 'token_bytes':
                def guarded_token_bytes(*args, **kwargs):
                    nbytes = args[0] if args else kwargs.get('nbytes', 32)
                    if nbytes is None:
                        nbytes = 32
                    if isinstance(nbytes, int) and nbytes > max_coll:
                        raise RuntimeError(
                            'secrets.token_bytes output exceeds sandbox '
                            'collection limit'
                        )
                    return value(*args, **kwargs)
                return guarded_token_bytes
            if attr_name == 'token_hex':
                def guarded_token_hex(*args, **kwargs):
                    nbytes = args[0] if args else kwargs.get('nbytes', 32)
                    if nbytes is None:
                        nbytes = 32
                    if isinstance(nbytes, int) and nbytes * 2 > max_coll:
                        raise RuntimeError(
                            'secrets.token_hex output exceeds sandbox '
                            'collection limit'
                        )
                    return value(*args, **kwargs)
                return guarded_token_hex
            if attr_name == 'token_urlsafe':
                def guarded_token_urlsafe(*args, **kwargs):
                    nbytes = args[0] if args else kwargs.get('nbytes', 32)
                    if nbytes is None:
                        nbytes = 32
                    if (
                        isinstance(nbytes, int)
                        and _estimate_urlsafe_len(nbytes) > max_coll
                    ):
                        raise RuntimeError(
                            'secrets.token_urlsafe output exceeds sandbox '
                            'collection limit'
                        )
                    return value(*args, **kwargs)
                return guarded_token_urlsafe
        if mod_name == 'hashlib' and callable(value):
            if attr_name in {'shake_128', 'shake_256'}:
                def guarded_shake_factory(*args, **kwargs):
                    return _wrap_shake_xof(value(*args, **kwargs))
                return guarded_shake_factory
            if attr_name == 'new':
                def guarded_new(*args, **kwargs):
                    algorithm = args[0] if args else kwargs.get('name')
                    result = value(*args, **kwargs)
                    if (
                        isinstance(algorithm, str)
                        and algorithm.lower() in {'shake_128', 'shake_256'}
                    ):
                        return _wrap_shake_xof(result)
                    return result
                return guarded_new
        import types as _types
        callable_types = (
            _types.FunctionType,
            _types.BuiltinFunctionType,
            _types.MethodType,
            _types.BuiltinMethodType,
        )
        if isinstance(value, callable_types):
            def guarded_module_callable(*args, **kwargs):
                return _sanitize_module_result(value(*args, **kwargs))
            return guarded_module_callable
        return _sanitize_module_result(value)

    def _make_module_proxy(mod):
        class _Proxy:
            __slots__ = ()
            def __getattribute__(self, name):
                if name in blocked_attrs:
                    raise RuntimeError(f"Access to '{name}' not allowed")
                if name.startswith('__') and name.endswith('__'):
                    if name not in safe_dunders:
                        raise RuntimeError(f"Access to '{name}' not allowed")
                elif name.startswith('_'):
                    raise RuntimeError(f"Access to '{name}' not allowed")
                mod_name = getattr(mod, '__name__', '')
                blocked_fns = _MODULE_BLOCKED_FUNCTIONS.get(mod_name, set())
                if name in blocked_fns:
                    raise RuntimeError(f"Access to '{mod_name}.{name}' not allowed")
                blocked_mod_attrs = _MODULE_BLOCKED_ATTRIBUTES.get(mod_name, set())
                if name in blocked_mod_attrs:
                    raise RuntimeError(f"Access to '{mod_name}.{name}' not allowed")
                import types as _types
                value = getattr(mod, name)
                try:
                    is_metaclass_constructor = (
                        isinstance(value, type) and issubclass(value, type)
                    )
                except TypeError:
                    is_metaclass_constructor = False
                if is_metaclass_constructor:
                    raise RuntimeError(
                        f"Access to metaclass constructor '{mod_name}.{name}' not allowed"
                    )
                if isinstance(value, _types.ModuleType):
                    top = getattr(value, '__name__', '').split('.')[0]
                    if top not in _WORKER_SAFE_MODULES:
                        raise RuntimeError(f"Access to module '{top}' via attribute not allowed")
                    return _make_module_proxy(value)
                return _wrap_module_callable(mod_name, name, value)
            def __repr__(self):
                return f"<sandboxed module '{getattr(mod, '__name__', '?')}'>"
        return _Proxy()

    # Pre-import modules needed for compiled Geno runtime prelude injection.
    # Other allowlisted modules are imported on demand by safe_import below
    # and then wrapped with the same module proxy.
    # "re" deliberately excluded to match the thread sandbox policy:
    # runtime builtins receive _re via explicit compiled-runtime injection,
    # so user code never needs to import re directly. Keeping it out prevents
    # the builtin-level ReDoS mitigations.
    import dataclasses
    import typing
    import math
    import copy
    import functools
    import codecs as _runtime_codecs
    import posixpath as _runtime_posixpath
    import random as _runtime_random
    import time as _runtime_time

    _IMPORT_PROXY_CACHE = {}

    def _proxied_import_module(mod):
        mod_name = getattr(mod, '__name__', '')
        cached = _IMPORT_PROXY_CACHE.get(mod_name)
        if cached is not None:
            return cached
        proxy = _make_module_proxy(mod)
        _IMPORT_PROXY_CACHE[mod_name] = proxy
        return proxy

    # Safe import that only allows whitelisted modules
    def safe_import(
        name: str,
        globals: dict | None = None,
        locals: dict | None = None,
        fromlist: tuple = (),
        level: int = 0,
    ) -> object:
        top_level = name.split('.', 1)[0]
        if top_level in _WORKER_SAFE_MODULES:
            mod = _REAL_IMPORT(name, globals, locals, fromlist, level)
            return _proxied_import_module(mod)
        if name == '_pylong':
            # CPython imports this in C, through this function, for the
            # arithmetic and text of large ints. It then reads sys.modules,
            # so a program that asks for the module gets None.
            _REAL_IMPORT(name)
            return None
        raise RuntimeError(f"Import of '{name}' is not allowed")

    # Block dangerous operations (but allow safe_import)
    blocked = {
        'eval', 'exec', 'compile', 'open', 'input',
        'globals', 'locals', 'vars', 'dir', 'setattr', 'delattr',
        'memoryview', 'bytearray', 'bytes', 'breakpoint',
    }
    def make_blocked(name):
        def blocked(*args, **kwargs):
            raise RuntimeError(f"Blocked: {name}()")
        return blocked
    for name in blocked:
        safe_builtins[name] = make_blocked(name)

    # Add safe import
    safe_builtins['__import__'] = safe_import
    def safe_getattr(obj, name, *default):
        if name in blocked_attrs:
            raise RuntimeError(f"Access to '{name}' not allowed")
        if name.startswith('__') and name.endswith('__'):
            if name not in safe_dunders:
                raise RuntimeError(f"Access to '{name}' not allowed")
        elif name.startswith('_'):
            raise RuntimeError(f"Access to '{name}' not allowed")
        if default:
            return getattr(obj, name, default[0])
        return getattr(obj, name)
    safe_builtins['getattr'] = safe_getattr
    def safe_hasattr(obj, name):
        if name in blocked_attrs:
            return False
        if name.startswith('__') and name.endswith('__'):
            if name not in safe_dunders:
                return False
        elif name.startswith('_'):
            return False
        return hasattr(obj, name)
    safe_builtins['hasattr'] = safe_hasattr

    # Capture output with limit enforcement
    max_output = config.get("max_output_length", 100000)
    allow_print = config.get("allow_print", True)
    output_buffer = []
    total_output_len = [0]  # Use list for mutable closure
    if _is_geno_cli:
        # Example output is counted, never shown: one output budget per run.
        total_output_len[0] = _geno_example_output_length
    def safe_print(*args, sep=' ', end='\n', **kwargs):
        if not allow_print:
            raise RuntimeError("print() is disabled in this sandbox")
        output = sep.join(str(a) for a in args) + end
        total_output_len[0] += len(output)
        if total_output_len[0] > max_output:
            error = RuntimeError(f"Output limit exceeded ({max_output} characters)")
            error._geno_limit = "output"
            raise error
        output_buffer.append(output)
        sys.stdout.write(output)
        # A timeout kills the worker; flushed output survives it (#130).
        sys.stdout.flush()
    safe_builtins['print'] = safe_print

    # Inject configurable collection size limit so the runtime prelude
    # picks it up via globals().get('_GENO_MAX_COLLECTION_SIZE', ...).
    max_coll = int(os.environ.get('GENO_MAX_COLLECTION_SIZE', 10_000_000))
    # Same pattern for the integer bit-length ceiling.
    max_int_bits = int(os.environ.get('GENO_MAX_INTEGER_BITS', 33_219))

    # The parent derives the recursion limit from the Geno call depth.
    recursion_limit = _fit_recursion_to_stack(
        int(os.environ.get('GENO_RECURSION_LIMIT', 150))
    )
    sys.setrecursionlimit(recursion_limit)

    globals_dict = {
        '__builtins__': safe_builtins,
        '__name__': '__sandbox__',
        '_GENO_CAPS': frozenset(config.get('runtime_capabilities', [])),
        '_GENO_MAX_COLLECTION_SIZE': max_coll,
        '_GENO_MAX_INTEGER_BITS': max_int_bits,
    }

    if config.get("compiled_runtime_prelude", False):
        import re as _re_mod

        def _geno_run_async(awaitable):
            # Lazy: importing asyncio costs ~30 ms of worker startup and
            # almost no compiled programs are async. The import runs in
            # this trusted worker scope, not the sandboxed globals.
            import asyncio as _asyncio

            return _asyncio.run(awaitable)

        globals_dict.update(
            {
                'dataclass': dataclasses.dataclass,
                '_dataclasses_fields': dataclasses.fields,
                '_dataclasses_replace': dataclasses.replace,
                'Any': typing.Any,
                'Callable': typing.Callable,
                'TypeVar': typing.TypeVar,
                'Generic': typing.Generic,
                'Optional': typing.Optional,
                'Union': typing.Union,
                'deepcopy': copy.deepcopy,
                'math': math,
                '_runtime_codecs': _runtime_codecs,
                '_runtime_posixpath': _runtime_posixpath,
                '_runtime_random': _runtime_random,
                '_runtime_time': _runtime_time,
                'cmp_to_key': functools.cmp_to_key,
                '_re': _re_mod,
                '_geno_run_async': _geno_run_async,
            }
        )

    # Python 3.9's dataclasses._is_type does
    #   sys.modules.get(cls.__module__).__dict__
    # @dataclass-decorated classes get __module__ = '__sandbox__' from the
    # exec namespace, but '__sandbox__' is not a real entry in sys.modules.
    # Create a fake module so the lookup succeeds instead of raising
    # AttributeError on None.__dict__.
    import types as _sandbox_types
    _fake_mod = _sandbox_types.ModuleType('__sandbox__')
    _fake_mod.__dict__.update(globals_dict)
    sys.modules['__sandbox__'] = _fake_mod

    # The isolated run's private host table (proposal 0013), injected after
    # the fake module copied the globals so it never reaches sys.modules.
    # Always present in this mode, empty when no granted capability needs
    # the host, so the runtime prelude never falls back to an import here.
    if _is_geno_cli:
        globals_dict['_GENO_HOST'] = _sandbox_types.MappingProxyType(
            _geno_host_table
        )

    # Apply the address-space limit only after trusted worker setup is done.
    try:
        import resource as _resource

        if memory_ceiling > 0:
            try:
                _resource.setrlimit(
                    _resource.RLIMIT_AS,
                    (memory_ceiling, memory_ceiling),
                )
            except (ValueError, OSError) as exc:
                _emit_worker_error(
                    f"startup_error: failed to set RLIMIT_AS: {exc}",
                    "startup_error",
                )
                sys.exit(1)
    except ImportError as exc:
        if os.name != "nt":
            _emit_worker_error(
                f"startup_error: resource module unavailable: {exc}",
                "startup_error",
            )
            sys.exit(1)

    try:
        if _prelude_blob_code is not None:
            # Hash-verified parent-built prelude (see framing block above).
            exec(_prelude_blob_code, globals_dict)  # nosec B102
        # Reuse the validated AST so the generated runtime prelude is parsed
        # only once within the worker's address-space budget (issue #286).
        program_code = compile(_tree, "<string>", "exec")
        del _tree
        exec(program_code, globals_dict)  # nosec B102
        result = globals_dict.get('__result__')
        # The parent keeps only the tail of stderr. A result line that cannot
        # fit inside that capture window would come back with its head cut
        # off and the run would be reported as a failure with a lost result;
        # emit a deterministic, parseable error instead.
        result_limit = int(config.get("stderr_result_limit", 0))
        # Serialize result (handle non-JSON types and long ints past CPython's digit limit)
        try:
            json_result = _worker_serialize_result(result, result_limit)
        except _WorkerResultTooLarge:
            _emit_worker_error(
                "result_too_large: serialized result exceeds the sandbox "
                "result limit of "
                + str(result_limit)
                + " (results must fit within max_output_length "
                + str(max_result_error)
                + " plus framing overhead)",
                "result_too_large",
            )
            sys.exit(1)
        if result_limit and len(json_result) + 1 > result_limit:
            _emit_worker_error(
                "result_too_large: serialized result is "
                + str(len(json_result))
                + " characters, exceeding the sandbox result limit of "
                + str(result_limit)
                + " (results must fit within max_output_length "
                + str(max_result_error)
                + " plus framing overhead)",
                "result_too_large",
            )
            sys.exit(1)
        sys.stderr.write(json_result + '\n')
    except MemoryError:
        sys.stderr.write(json.dumps({
            "result": None,
            "success": False,
            "error": "resource_limit: memory limit exceeded",
            "error_type": "resource_limit",
        }) + '\n')
        sys.exit(1)
    except Exception as e:
        detail = str(e) or type(e).__name__
        if (
            _is_geno_cli
            and isinstance(e, RecursionError)
            and detail.startswith("maximum recursion depth exceeded")
        ):
            # As geno/_runtime_support.py _geno_uncaught_message says it.
            detail = "Maximum recursion depth exceeded. Check for infinite recursion."
        # Compiled Geno programs raise only sanctioned RuntimeError-style
        # errors. Any other type reaching here is an internal codegen/toolchain
        # defect, not a user-program error; tag it with the exception type so
        # the two are distinguishable instead of collapsing to a bare message.
        if not isinstance(e, RuntimeError):
            detail = type(e).__name__ + ": " + detail
        error_msg = _truncate_worker_text(detail, max_error_text)
        payload = {"result": None, "success": False, "error": error_msg}
        # Only the trusted runtime's _require_cap tags a denial; the parent
        # relies on this field, never on the (program-controllable) message.
        denied_cap = getattr(e, "_geno_capability_denied", None)
        if type(e) is RuntimeError and isinstance(denied_cap, str):
            payload["error_type"] = "capability_denied"
            payload["capability"] = denied_cap
        if type(e) is RuntimeError and getattr(e, "_geno_limit", None) == "output":
            payload["limit"] = "output"
        # Likewise only the isolated run's trusted env binding tags a name
        # outside the --allow-env allowlist.
        denied_env = getattr(e, "_geno_env_policy_denied", None)
        if type(e) is RuntimeError and isinstance(denied_env, str):
            payload["error_type"] = "env_policy_denied"
            payload["env_name"] = denied_env[:256]
        # The Geno location and stack of a failure in compiled `main`
        # (proposal 0018), mapped by the trusted reporter through the
        # program's trace table, which is treated as untrusted data. The
        # object keeps to its own serialized budget, so it never costs the
        # message its share of the parent's capture window.
        if _is_geno_cli:
            try:
                _trace_table = globals_dict.get('_GENO_TRACE')
                _trace_anchor = globals_dict.get('_geno_trace_anchor')
                if (
                    type(_trace_table) is str
                    and type(_trace_anchor) is type(_emit_worker_error)
                ):
                    _trace = _encode_trace_payload(
                        *_trusted_failure_report(e, _trace_table, _trace_anchor)
                    )
                    if _trace is not None:
                        payload["trace"] = _trace
            except Exception:
                pass
        # Opt-in debug escape hatch: when the parent enables it, carry the
        # worker traceback so a compiler-bug report from the process-isolated
        # path is diagnosable. Off by default (never leaks internals).
        if config.get("debug"):
            import traceback as _traceback
            payload["traceback"] = _truncate_worker_text(
                _traceback.format_exc(), max_error_text
            )
        sys.stderr.write(json.dumps(payload) + '\n')
        sys.exit(1)

if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except MemoryError:
        _emit_worker_error(
            "resource_limit: memory limit exceeded during sandbox startup",
            "resource_limit",
        )
        sys.exit(1)
    except BaseException as exc:
        detail = str(exc) or type(exc).__name__
        _emit_worker_error(
            f"startup_error: {type(exc).__name__}: {detail}",
            "startup_error",
        )
        sys.exit(1)
"""

    def _create_worker_script(self) -> str:
        """Create the worker script that runs in the subprocess."""
        trusted_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), os.pardir)
        )
        trusted_import_paths = self._worker_import_paths()
        return (
            f"_GENO_TRUSTED_ROOT = {trusted_root!r}\n"
            f"_GENO_TRUSTED_IMPORT_PATHS = {trusted_import_paths!r}\n"
            + self._WORKER_SCRIPT
        )

    def _create_restricted_env(
        self, config_overrides: dict[str, Any] | None = None
    ) -> dict:
        """Create a restricted environment for the subprocess."""
        # Start with a minimal environment
        sandbox_home = os.path.realpath(tempfile.gettempdir())
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": sandbox_home,
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }

        if self.system == "Windows":
            for name in (
                "SystemRoot",
                "WINDIR",
                "COMSPEC",
                "PATHEXT",
                "TEMP",
                "TMP",
            ):
                value = os.environ.get(name)
                if value:
                    env[name] = value
            env["USERPROFILE"] = sandbox_home

        # On macOS, we might need TMPDIR
        if self.system == "Darwin":
            env["TMPDIR"] = os.environ.get("TMPDIR", "/tmp")  # nosec B108

        # Pass sandbox configuration as JSON via environment variable
        worker_config: dict[str, Any] = {
            "parent_pid": os.getpid(),
            "worker_wall_limit": (
                min(
                    self.config.timeout + self._ORPHAN_GRACE_SECONDS,
                    self._MAX_ORPHAN_SECONDS,
                )
                if self.config.timeout is not None
                else 0
            ),
            "max_memory_bytes": self.config.max_memory_bytes or 0,
            "max_cpu_time": (
                math.ceil(self.config.max_cpu_time)
                if self.config.max_cpu_time is not None
                else 0
            ),
            "max_file_size_bytes": self.config.max_file_size_bytes,
            "max_processes": self.config.max_processes,
            "max_output_length": self.config.max_output_length,
            # Parent-side stderr capture bound (max_output_length + framing
            # overhead). The worker refuses to emit a success-result line
            # that could not survive the parent's tail capture, so oversized
            # results fail with an explicit error instead of being lost.
            "stderr_result_limit": self._stderr_result_limit(),
            "allow_print": self.config.allow_print,
            "blocked_attrs": sorted(BLOCKED_ATTRIBUTES),
            "dangerous_dunders": sorted(_DANGEROUS_DUNDERS),
            "format_methods": sorted(_FORMAT_METHODS),
            "safe_dunders": sorted(SAFE_DUNDERS),
            "worker_ast_blocked_builtins": sorted(_WORKER_AST_BLOCKED_BUILTINS),
            "worker_compiled_internal_names": sorted(_WORKER_COMPILED_INTERNAL_NAMES),
            # Text trust is derived only inside the Geno frontend worker.
            "trusted_prelude_line_count": 0,
            # __build_class__ is needed by the worker for compiled Geno
            # code (runtime prelude classes, @dataclass definitions).
            # The worker's __getattribute__ check prevents abuse.
            "safe_builtins": sorted(SAFE_BUILTINS.keys()) + ["__build_class__"],
            "safe_import_allowlist": sorted(_SAFE_IMPORT_ALLOWLIST),
            "module_blocked_functions": {
                module: sorted(names)
                for module, names in sorted(_MODULE_BLOCKED_FUNCTIONS.items())
            },
            "module_blocked_attributes": {
                module: sorted(names)
                for module, names in sorted(_MODULE_BLOCKED_ATTRIBUTES.items())
            },
            "compiled_runtime_prelude": self.config.compiled_runtime_prelude,
            # Opt-in worker traceback for diagnosing compiler/codegen bugs on
            # the process-isolated path. Off unless GENO_SANDBOX_DEBUG is set.
            "debug": _sandbox_debug_enabled(),
        }
        if config_overrides:
            worker_config.update(config_overrides)
        env["GENO_SANDBOX_CONFIG"] = json.dumps(worker_config)

        # Forward collection size limit to the runtime support module
        env["GENO_MAX_COLLECTION_SIZE"] = str(self.config.max_collection_size)

        # Forward integer bit-length ceiling to the runtime support module
        env["GENO_MAX_INTEGER_BITS"] = str(self.config.max_integer_bits)

        # Forward recursion limit — the worker reads this and calls
        # sys.setrecursionlimit before executing user code.  Each Geno call
        # uses ~4-5 Python frames, so mirror the interpreter's headroom.
        env["GENO_RECURSION_LIMIT"] = str(self.config.max_recursion_depth * 6 + 100)

        # Forward program args for cli_args() builtin
        if (
            "GENO_CLI_ARGS" in os.environ
            and (config_overrides or {}).get("worker_mode") != "python_benchmark"
        ):
            env["GENO_CLI_ARGS"] = os.environ["GENO_CLI_ARGS"]

        # An isolated run's `http` grant carries the caller's TLS trust
        # variables in its run policy (proposal 0013), so OpenSSL in the
        # worker trusts what it trusts in the `--unsafe` CLI process. Without
        # `http` the policy holds none and nothing is added.
        if (config_overrides or {}).get("worker_mode") == "geno_cli":
            from .isolated_host import isolated_worker_environment

            env.update(
                isolated_worker_environment((config_overrides or {}).get("run_policy"))
            )

        return env


def run_in_process(
    code: str, config: ProcessSandboxConfig | None = None
) -> tuple[Any, str]:
    """
    Run code in a process-isolated sandbox with hard timeouts.

    This is more secure than run_sandboxed() as it provides:
    - True timeout enforcement (process can be killed)
    - Memory limits (POSIX rlimit / Windows Job)
    - Process isolation

    Args:
        code: Python code to execute
        config: Process sandbox configuration

    Returns:
        Tuple of (execution result, captured output)

    Raises:
        TimeoutError: If execution exceeds time limit
        SecurityViolation: If code fails safety validation
        SandboxError: If the worker's result channel is lost, or reading its
            stdout or stderr failed (never silently reported as success)
        RuntimeError: If execution fails
    """
    sandbox = ProcessSandbox(config)
    result, output, error = sandbox.execute(code)

    if error is not None:
        raise RuntimeError(error)

    return result, output


# =============================================================================
# Validation Helpers
# =============================================================================

# Dunder methods that bypass safe_getattr at the C level.
# __getattribute__/__getattr__: intercept all attribute access at C level.
# __del__: destructor runs at GC time outside sandbox control flow.
# __init_subclass__: called by class machinery when a subclass is created.
# __set_name__: called by class machinery for descriptor assignment.
# __class_getitem__: called by cls[args] subscript at C level.
# __get__/__set__/__delete__: descriptor hooks run during attribute access.
# __index__/__length_hint__: invoked by Python internals for indexing/sizing.
# __new__/__mro_entries__/__instancecheck__/__subclasscheck__: class machinery.
_DANGEROUS_DUNDERS = frozenset(
    {
        "__getattribute__",
        "__getattr__",
        "__setattr__",
        "__delattr__",
        "__new__",
        "__del__",
        "__get__",
        "__set__",
        "__delete__",
        "__index__",
        "__length_hint__",
        "__init_subclass__",
        "__set_name__",
        "__class_getitem__",
        "__mro_entries__",
        "__instancecheck__",
        "__subclasscheck__",
    }
)

_FORMAT_METHODS = frozenset({"format", "format_map"})

# The process sandbox worker always runs this AST filter, even when
# strict=False in the parent process, so it must stay limited to names
# that are genuinely dangerous regardless of local shadowing.
# Informational/REPL helpers like help() and quit() are blocked as
# builtins in the thread sandbox, but they should still be legal local
# function names in non-strict process execution.
_WORKER_COMPILED_INTERNAL_NAMES = (
    frozenset(
        {
            # The program namespace's builtins: binding it would replace the
            # builtins of every function defined after it.
            "__builtins__",
            "_GENO_CAPS",
            "_GENO_CAPS_FROM_ARGV",
            "_bounded_regex_replace",
            "_dataclasses_fields",
            "_object_getattribute",
            "_re",
            "_runtime_codecs",
            "_runtime_posixpath",
            "_runtime_random",
            "_runtime_time",
            "cmp_to_key",
            "deepcopy",
            "math",
        }
    )
    # The isolated run's private host channel (proposal 0013).
    | ISOLATED_HOST_PRIVATE_NAMES
)


_WORKER_AST_BLOCKED_BUILTINS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "input",
        "globals",
        "locals",
        "vars",
        "dir",
        "setattr",
        "delattr",
        "memoryview",
        "bytearray",
        "bytes",
        "breakpoint",
    }
)


@lru_cache(maxsize=4)
def _cached_dangerous_dunder_error(code: str) -> str | None:
    """Return a SecurityViolation message if *code* defines a dangerous dunder."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"Invalid Python syntax: {exc}"

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for child in ast.walk(node):
            dangerous_name: str | None = None
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name in _DANGEROUS_DUNDERS:
                    dangerous_name = child.name
            elif isinstance(child, ast.Assign):
                for target in child.targets:
                    if isinstance(target, ast.Name) and target.id in _DANGEROUS_DUNDERS:
                        dangerous_name = target.id
            elif isinstance(child, ast.AnnAssign) and isinstance(
                child.target, ast.Name
            ):
                if child.target.id in _DANGEROUS_DUNDERS:
                    dangerous_name = child.target.id
            if dangerous_name:
                return (
                    f"Class '{node.name}' defines {dangerous_name} "
                    f"which is not allowed (bypasses sandbox attribute controls)"
                )
    return None


def _reject_dangerous_dunders(code: str) -> None:
    """Reject class definitions containing dangerous dunder overrides.

    Dunders in ``_DANGEROUS_DUNDERS`` are called by Python's class machinery
    at the C level, bypassing the sandbox's ``safe_getattr`` wrapper.  This
    mirrors the identical check in the process sandbox worker.

    Raises :class:`SecurityViolation` if a dangerous dunder is found.
    """
    from .compiler import _stripped_runtime_prelude

    prefix = _stripped_runtime_prelude()
    if prefix and code.startswith(prefix):
        prefix_err = _cached_dangerous_dunder_error(prefix)
        if prefix_err is not None:
            raise SecurityViolation(prefix_err)
        tail = code[len(prefix) :]
        if not tail:
            return
        tail_err = _cached_dangerous_dunder_error(tail)
        if tail_err is not None:
            raise SecurityViolation(tail_err)
        return
    err = _cached_dangerous_dunder_error(code)
    if err is not None:
        raise SecurityViolation(err)


@lru_cache(maxsize=8)
def _cached_safety_scan(code: str) -> tuple[str, ...]:
    """Parse *code* and collect _SafetyVisitor warnings (memoized).

    The cache exists for the compiler's constant runtime prelude, which CLI
    runs would otherwise re-parse and re-walk (~4k lines) on every
    invocation. Memoization is sound because the scan is a pure function of
    the source text.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return (f"Invalid Python syntax: {exc}",)

    visitor = _SafetyVisitor()
    visitor.visit(tree)
    return tuple(visitor.warnings)


def validate_code_safety(code: str) -> list[str]:
    """
    Perform static analysis to detect potentially dangerous patterns.

    Uses AST analysis rather than regex for robust detection.  This is a
    defense-in-depth measure -- the runtime sandbox is the primary security
    boundary.  AST-based checking catches aliasing tricks like
    ``e = eval; e('x')`` that a simple regex would miss.

    Returns a list of warnings (empty if code appears safe).

    When *code* starts with the compiler's constant runtime prelude, the
    prelude prefix and the remainder are scanned separately so the prefix
    scan can be reused across invocations. This is equivalent to scanning
    the concatenation: _SafetyVisitor keeps no state across statements
    (every check is node-local), the prelude is a complete module so the
    split falls on a top-level statement boundary, and if a remainder ever
    failed to parse standalone the scan fails closed with a syntax warning
    rather than missing nodes.
    """
    from .compiler import _stripped_runtime_prelude

    prefix = _stripped_runtime_prelude()
    if prefix and len(code) > len(prefix) and code.startswith(prefix):
        return list(_cached_safety_scan(prefix)) + list(
            _cached_safety_scan(code[len(prefix) :])
        )
    return list(_cached_safety_scan(code))


class _SafetyVisitor(ast.NodeVisitor):
    """AST visitor that flags dangerous patterns."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    # -- imports -------------------------------------------------------------

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top_level = alias.name.split(".")[0]
            if top_level in BLOCKED_MODULES:
                self.warnings.append(f"Potentially dangerous import: {top_level}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module:
            top_level = node.module.split(".")[0]
            if top_level in BLOCKED_MODULES:
                self.warnings.append(f"Potentially dangerous import: {top_level}")
        self.generic_visit(node)

    # -- calls ---------------------------------------------------------------

    def visit_Call(self, node: ast.Call) -> None:
        # Direct call: eval('x')
        if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_BUILTINS:
            self.warnings.append(f"Potentially dangerous call: {node.func.id}()")
        # Method call: "...".format(...) / str.format(...)
        if isinstance(node.func, ast.Attribute):
            if node.func.attr in _FORMAT_METHODS:
                self.warnings.append(
                    f"str.{node.func.attr}() can bypass sandbox attribute "
                    f"restrictions via format spec traversal"
                )
        # getattr() with computed (non-literal) attribute name
        if isinstance(node.func, ast.Name) and node.func.id == "getattr":
            if len(node.args) >= 2:
                attr_arg = node.args[1]
                if not isinstance(attr_arg, ast.Constant):
                    self.warnings.append(
                        "getattr() with computed attribute name may bypass "
                        "static attribute checks"
                    )
        self.generic_visit(node)

    # -- attribute access ----------------------------------------------------

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in BLOCKED_ATTRIBUTES:
            self.warnings.append(f"Potentially dangerous attribute access: {node.attr}")
        elif node.attr.startswith("__") and node.attr.endswith("__"):
            if node.attr not in SAFE_DUNDERS:
                self.warnings.append(
                    f"Potentially dangerous attribute access: {node.attr}"
                )
        elif node.attr.startswith("_"):
            self.warnings.append(
                f"Access to private attribute '{node.attr}' may bypass "
                f"sandbox attribute controls"
            )
        self.generic_visit(node)

    # -- class definitions ---------------------------------------------------

    # The ``class`` statement is the standard way to create classes with custom
    # ``__getattribute__``, which bypasses safe_getattr at the C level --
    # the same escape vector that motivated blocking 3-arg type().
    # Compiled Geno code uses @dataclass (compiler-controlled), not user-
    # authored class bodies, so this only fires for injected/raw Python.

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.warnings.append(
            f"Class definition '{node.name}' could bypass sandbox attribute "
            f"access controls via custom __getattribute__"
        )
        self.generic_visit(node)

    # -- alias detection: e = eval -------------------------------------------

    def visit_Assign(self, node: ast.Assign) -> None:
        if isinstance(node.value, ast.Name) and node.value.id in BLOCKED_BUILTINS:
            self.warnings.append(
                f"Potentially dangerous alias of blocked builtin: {node.value.id}"
            )
        self.generic_visit(node)

    # -- string concatenation reconstructing blocked names -------------------

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Add):
            if isinstance(node.left, ast.Constant) and isinstance(
                node.right, ast.Constant
            ):
                if isinstance(node.left.value, str) and isinstance(
                    node.right.value, str
                ):
                    combined = node.left.value + node.right.value
                    if combined in BLOCKED_ATTRIBUTES:
                        self.warnings.append(
                            f"String concatenation reconstructs blocked "
                            f"attribute name '{combined}'"
                        )
        self.generic_visit(node)

    # -- blocked attribute names as string literals --------------------------

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and node.value in BLOCKED_ATTRIBUTES:
            # Only flag dunder-style names to avoid false positives on common
            # strings like "format".  Non-dunder blocked attrs (format,
            # format_map, gi_frame) are caught at runtime by safe_getattr and
            # by the worker AST attribute-position check.
            val = node.value
            if val.startswith("__") and val.endswith("__"):
                self.warnings.append(
                    f"String literal '{val}' matches a blocked attribute name"
                )
        self.generic_visit(node)


def is_safe_value(value: Any) -> bool:
    """Check if a value is safe to include in sandbox globals.

    Uses an allowlist approach: only values whose origin is known-safe are
    accepted.  Anything not explicitly permitted is rejected.
    """
    # Safe primitive types
    if isinstance(value, (int, float, str, bool, type(None))):
        return True

    # Safe collections of safe values
    if isinstance(value, (list, tuple, set, frozenset)):
        return all(is_safe_value(item) for item in value)

    if isinstance(value, dict):
        return all(is_safe_value(k) and is_safe_value(v) for k, v in value.items())

    # Type objects: only allow from builtins or geno.*
    if isinstance(value, type):
        module = getattr(value, "__module__", None)
        if not isinstance(module, str):
            return False
        return module == "builtins" or module.startswith("geno.")

    # Callables: allowlist by origin
    if callable(value):
        module = getattr(value, "__module__", None)
        # Lambdas/closures have no module (or it is the sandbox module)
        if module is None:
            return True
        # Geno-defined callables
        if module.startswith("geno."):
            return True
        # Builtins that are in our safe set
        if module == "builtins":
            name = getattr(value, "__name__", None)
            return name in SAFE_BUILTINS
        return False

    return False


# =============================================================================
# Safe Attribute Access (exported functions)
# =============================================================================


def safe_getattr(obj: Any, name: str, *default) -> Any:
    """
    Safe version of getattr that blocks access to dangerous attributes.

    This prevents sandbox escape attempts via attribute access chains like:
    ().__class__.__bases__[0].__subclasses__()

    Args:
        obj: Object to get attribute from
        name: Attribute name
        default: Optional default value if attribute doesn't exist

    Returns:
        The attribute value

    Raises:
        SecurityViolation: If attempting to access a blocked attribute
    """
    if name in BLOCKED_ATTRIBUTES:
        raise SecurityViolation(
            f"Access to attribute '{name}' is not allowed in sandbox"
        )

    # Block dunder attributes except safe ones
    if name.startswith("__") and name.endswith("__"):
        if name not in SAFE_DUNDERS:
            raise SecurityViolation(
                f"Access to attribute '{name}' is not allowed in sandbox"
            )
    # Block single underscore private attributes
    elif name.startswith("_"):
        raise SecurityViolation(
            f"Access to private attribute '{name}' is not allowed in sandbox"
        )

    if default:
        return getattr(obj, name, default[0])
    return getattr(obj, name)


def safe_hasattr(obj: Any, name: str) -> bool:
    """
    Safe version of hasattr that blocks access to dangerous attributes.

    Must mirror the access policy of safe_getattr: allow SAFE_DUNDERS,
    block other dunders and private attributes.

    Args:
        obj: Object to check attribute on
        name: Attribute name

    Returns:
        True if the object has the attribute and it's safe to access
    """
    if name in BLOCKED_ATTRIBUTES:
        return False
    if name.startswith("__") and name.endswith("__"):
        if name not in SAFE_DUNDERS:
            return False
    elif name.startswith("_"):
        return False
    return hasattr(obj, name)


# =============================================================================
# Convenience Functions
# =============================================================================


def _sandbox_config_to_process_config(
    config: SandboxConfig,
) -> "ProcessSandboxConfig":
    return ProcessSandboxConfig(
        timeout=config.timeout,
        max_memory_bytes=config.max_memory_bytes,
        max_cpu_time=config.max_cpu_time,
        max_file_size_bytes=config.max_file_size_bytes,
        max_processes=config.max_processes,
        strict=config.strict,
        max_output_length=config.max_output_length,
        allow_print=config.allow_print,
        max_collection_size=config.max_collection_size,
        max_integer_bits=config.max_integer_bits,
        max_recursion_depth=config.max_recursion_depth,
        compiled_runtime_prelude=config.compiled_runtime_prelude,
        trusted_prelude_line_count=config.trusted_prelude_line_count,
    )


def run_sandboxed(
    code: str, config: SandboxConfig | None = None, use_process: bool = True
) -> tuple[Any, str]:
    """
    Run code in a sandbox and return (result, output).

    Uses ProcessSandbox for maximum security with hard timeouts.
    The ``use_process`` parameter is deprecated and ignored — process
    isolation is always used.

    Args:
        code: Python code to execute
        config: Sandbox configuration
        use_process: Deprecated, ignored.  Kept for API compatibility.

    Returns:
        Tuple of (execution result, captured output)

    Raises:
        SecurityViolation: If code fails safety validation (in strict mode) or attempts blocked operations
        TimeoutError: If execution exceeds time limit
    """
    effective_config = config or SandboxConfig()

    # Validate code safety BEFORE execution (strict mode only — matching
    # ProcessSandbox.execute; the warnings are unused otherwise and the
    # worker-side AST validator still runs unconditionally either way).
    if effective_config.strict:
        warnings = validate_code_safety(code)
        if warnings:
            raise SecurityViolation(
                f"Code failed safety validation: {'; '.join(warnings)}"
            )

    process_config = _sandbox_config_to_process_config(effective_config)
    return run_in_process(code, process_config)


def check_sandbox_escape(code: str) -> bool:
    """
    Check if code might attempt to escape the sandbox.

    Returns True if potential escape attempt detected.
    """
    warnings = validate_code_safety(code)
    return len(warnings) > 0
