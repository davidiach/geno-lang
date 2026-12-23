"""Geno Model Context Protocol (MCP) server.

Exposes Geno's static checking, automated fixing, sandboxed testing,
canonical formatting, prefix constraint inspection, and documentation
extraction over stdio JSON-RPC 2.0 using only the Python standard library.

Security model:
    - All filesystem paths are resolved and strictly confined to ``root``.
    - Symlinks that resolve outside ``root`` are rejected.
    - Disk writes require explicit ``write: true`` on ``geno_fix`` or
      ``geno_fmt`` and are refused altogether when ``read_only=True``.
    - ``geno_test`` executes under Geno's sandboxed test configuration with
      bounded wall-clock timeouts and step limits; ``ffi`` is never granted.
"""

from __future__ import annotations

import contextlib
import difflib
import io
import json
import math
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable, Mapping, NoReturn

from ._version import __version__
from .api import check, check_path, constrain_prefix, fix
from .dependency_graph import DependencyGraphError
from .doc_generator import (
    FuncDoc,
    ImplDoc,
    ModuleDoc,
    TraitDoc,
    TypeAliasDoc,
    TypeDoc,
    _render_field,
    _render_type,
    _render_type_params,
    document_inline_source,
    generate_html,
    parse_module,
    resolve_doc_modules,
)
from .execution_limits import (
    DEFAULT_PROPERTY_SEED,
    DEFAULT_PROPERTY_TRIALS,
    MAX_PROPERTY_TRIALS,
)
from .formatter import FormatError, format_source
from .lexer import LexerError
from .parser import ParseError, ParseErrors
from .project_graph import ProjectGraphError
from .project_resolution import ProjectResolutionError
from .property_check import PropertyConfig
from .source_files import rewrite_source
from .test_runner import (
    REAL_BACKENDS,
    BackendComparison,
    SuiteResult,
    default_test_sandbox_config,
    discover_files,
    discover_own_files,
    find_divergences,
    run_project_test_suite,
    run_test_suite,
)
from .workspace_boundary import project_workspace

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

MAX_MESSAGE_BYTES = 10 * 1024 * 1024  # 10 MiB per JSON-RPC message
DEFAULT_MCP_TEST_TIMEOUT = 5.0
MAX_MCP_TEST_TIMEOUT = 30.0
DEFAULT_MAX_FIX_ROUNDS = 10
MAX_FIX_ROUNDS = 20

VALID_TARGETS: tuple[str, ...] = (
    "python-cli",
    "node-cli",
    "browser",
    "python-hosted",
)
VALID_EXAMPLE_POLICIES: tuple[str, ...] = ("all", "exported", "off")
VALID_TEST_BACKENDS: tuple[str, ...] = ("interpreter", "python", "js", "all")
VALID_DOC_FORMATS: tuple[str, ...] = ("json", "markdown", "html")

# JSON-RPC 2.0 error codes.
JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

# The header names of LSP-style framing. Any other line is a whole message.
_FRAME_HEADER_RE = re.compile(rb"content-(?:length|type)\s*:", re.IGNORECASE)

_PACKAGE_DIR = Path(__file__).resolve().parent
_STDLIB_DIR = _PACKAGE_DIR / "std"
_TARGETS_PATH = _PACKAGE_DIR / "targets.toml"

_SERVER_INSTRUCTIONS = (
    "Geno MCP server. Use geno_check to type-check code or project paths, "
    "geno_fix to apply compiler-suggested fixes, geno_test to execute "
    "example clauses, test blocks, and optional property checks, geno_fmt "
    "to format Geno source canonically, geno_constrain to inspect valid next "
    "tokens for a partial prefix, and geno_doc to extract module signatures. "
    "Read geno://targets and geno://stdlib resources for target capabilities "
    "and standard-library APIs."
)


class _ToolInputError(ValueError):
    """Invalid argument, missing file, or security boundary violation in a tool call."""


@dataclass(frozen=True)
class McpServerConfig:
    """Configuration for ``GenoMcpServer``."""

    root: Path
    read_only: bool = False
    max_message_bytes: int = MAX_MESSAGE_BYTES

    def __post_init__(self) -> None:
        if self.max_message_bytes <= 0:
            raise ValueError("max_message_bytes must be a positive integer")


# ---------------------------------------------------------------------------
# Tool definitions (JSON Schema + MCP annotations)
# ---------------------------------------------------------------------------

_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "geno_check",
        "description": (
            "Parse, type-check, and target-validate Geno source code or a "
            "workspace file/project without executing it. Returns structured "
            "diagnostics with codes, locations, suggestions, and machine fixes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Inline Geno source code (mutually exclusive with path).",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a .geno file or project directory within the "
                        "server root (mutually exclusive with source)."
                    ),
                },
                "filename": {
                    "type": "string",
                    "description": "Logical filename for inline source diagnostics (default: Main.geno).",
                },
                "modules": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Optional map of module names to Geno source strings.",
                },
                "target": {
                    "type": "string",
                    "enum": list(VALID_TARGETS),
                    "description": "Optional execution target profile to validate against.",
                },
                "example_policy": {
                    "type": "string",
                    "enum": list(VALID_EXAMPLE_POLICIES),
                    "description": "Example requirement policy for inline source checks (default: all).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "geno_fix",
        "description": (
            "Apply unambiguous compiler-provided fixes iteratively to Geno "
            "source or a workspace file, then re-check and return the fixed "
            "source and any remaining diagnostics. Files on disk are only "
            "modified when write=true and the server is not read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Inline Geno source code (mutually exclusive with path).",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a .geno file within the server root "
                        "(mutually exclusive with source)."
                    ),
                },
                "filename": {
                    "type": "string",
                    "description": "Logical filename for inline source (default: Main.geno).",
                },
                "modules": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Optional map of module names to Geno source strings.",
                },
                "target": {
                    "type": "string",
                    "enum": list(VALID_TARGETS),
                    "description": "Optional execution target profile.",
                },
                "max_rounds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_FIX_ROUNDS,
                    "description": f"Maximum fix rounds (default: {DEFAULT_MAX_FIX_ROUNDS}).",
                },
                "write": {
                    "type": "boolean",
                    "description": "Write fixed source back to path (default: false; rejected in read-only mode).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "geno_test",
        "description": (
            "Run Geno example clauses, test blocks, and optional property "
            "checks against inline source or a workspace file/project under "
            "sandboxed execution limits."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Inline Geno source code (mutually exclusive with path).",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a .geno file or project directory within the "
                        "server root (mutually exclusive with source)."
                    ),
                },
                "filter": {
                    "type": "string",
                    "description": "Optional substring filter for test/function names.",
                },
                "target": {
                    "type": "string",
                    "enum": list(VALID_TARGETS),
                    "description": "Optional target profile to validate before running.",
                },
                "backend": {
                    "type": "string",
                    "enum": list(VALID_TEST_BACKENDS),
                    "description": "Test backend: interpreter (default), python, js, or all.",
                },
                "properties": {
                    "type": "boolean",
                    "description": "Run property checks on requires/ensures contracts (interpreter only).",
                },
                "trials": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_PROPERTY_TRIALS,
                    "description": "Number of generated inputs per function (requires properties=true).",
                },
                "seed": {
                    "type": "integer",
                    "description": "Deterministic PRNG seed for property checks (requires properties=true).",
                },
                "timeout": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "maximum": MAX_MCP_TEST_TIMEOUT,
                    "description": (
                        f"Per-case timeout in seconds (default: {DEFAULT_MCP_TEST_TIMEOUT}, "
                        f"max: {MAX_MCP_TEST_TIMEOUT})."
                    ),
                },
                "max_steps": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional interpreter step cap per test case.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "geno_fmt",
        "description": (
            "Format Geno source code or workspace .geno files canonically and "
            "return unified diffs. Files on disk are only modified when "
            "write=true, check=false, and the server is not read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Inline Geno source code (mutually exclusive with path).",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a .geno file or directory within the server "
                        "root (mutually exclusive with source)."
                    ),
                },
                "check": {
                    "type": "boolean",
                    "description": "Check formatting without modifying files (default: false).",
                },
                "write": {
                    "type": "boolean",
                    "description": "Write formatted output back to disk for path (default: false).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "geno_constrain",
        "description": (
            "Inspect valid next-token constraints and unclosed block endings "
            "for a partial Geno source prefix."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prefix": {
                    "type": "string",
                    "description": "Partial Geno source code prefix.",
                },
            },
            "required": ["prefix"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "geno_doc",
        "description": (
            "Extract structured API documentation (signatures, types, traits, "
            "contracts, examples, and doc comments) from Geno source or a "
            "workspace file/project as JSON, Markdown, or HTML."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Inline Geno source code (mutually exclusive with path).",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a .geno file or project directory within the "
                        "server root (mutually exclusive with source)."
                    ),
                },
                "filename": {
                    "type": "string",
                    "description": "Logical filename for inline source (default: Main.geno).",
                },
                "format": {
                    "type": "string",
                    "enum": list(VALID_DOC_FORMATS),
                    "description": "Output format: json (default), markdown, or html.",
                },
                "title": {
                    "type": "string",
                    "description": "Document title for html/markdown output (default: Geno Documentation).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
)


# ---------------------------------------------------------------------------
# Argument validation helpers
# ---------------------------------------------------------------------------


def _require_str(args: Mapping[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str):
        raise _ToolInputError(f"Argument '{key}' must be a string")
    return value


def _optional_str(
    args: Mapping[str, Any],
    key: str,
    *,
    default: str | None = None,
    allowed: tuple[str, ...] | None = None,
) -> str | None:
    if key not in args or args[key] is None:
        return default
    value = args[key]
    if not isinstance(value, str):
        raise _ToolInputError(f"Argument '{key}' must be a string")
    if allowed is not None and value not in allowed:
        choices = ", ".join(allowed)
        raise _ToolInputError(
            f"Argument '{key}' must be one of: {choices} (got {value!r})"
        )
    return value


def _optional_bool(args: Mapping[str, Any], key: str, *, default: bool = False) -> bool:
    if key not in args or args[key] is None:
        return default
    value = args[key]
    if not isinstance(value, bool):
        raise _ToolInputError(f"Argument '{key}' must be a boolean")
    return value


def _optional_int(
    args: Mapping[str, Any],
    key: str,
    *,
    default: int | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    if key not in args or args[key] is None:
        return default
    value = args[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise _ToolInputError(f"Argument '{key}' must be an integer")
    if minimum is not None and value < minimum:
        raise _ToolInputError(f"Argument '{key}' must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise _ToolInputError(f"Argument '{key}' must be <= {maximum}")
    return value


def _optional_float(
    args: Mapping[str, Any],
    key: str,
    *,
    default: float,
    minimum_exclusive: float = 0.0,
    maximum: float | None = None,
) -> float:
    if key not in args or args[key] is None:
        return default
    value = args[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _ToolInputError(f"Argument '{key}' must be a number")
    try:
        result = float(value)
    except OverflowError:  # an integer above the float range
        result = math.inf
    if not math.isfinite(result) or result <= minimum_exclusive:
        raise _ToolInputError(f"Argument '{key}' must be a positive finite number")
    if maximum is not None and result > maximum:
        raise _ToolInputError(f"Argument '{key}' must be <= {maximum}")
    return result


def _optional_modules(args: Mapping[str, Any]) -> dict[str, str] | None:
    if "modules" not in args or args["modules"] is None:
        return None
    raw = args["modules"]
    if not isinstance(raw, Mapping):
        raise _ToolInputError(
            "Argument 'modules' must be an object mapping names to source strings"
        )
    modules: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise _ToolInputError(
                "Every entry in 'modules' must map a string name to a string source"
            )
        modules[key] = value
    return modules


def _require_source_or_path(args: Mapping[str, Any]) -> tuple[str | None, str | None]:
    has_source = "source" in args and args["source"] is not None
    has_path = "path" in args and args["path"] is not None
    if has_source == has_path:
        raise _ToolInputError("Provide exactly one of 'source' or 'path'")
    if has_source:
        return _require_str(args, "source"), None
    return None, _require_str(args, "path")


# ---------------------------------------------------------------------------
# Documentation serializers (JSON & Markdown)
# ---------------------------------------------------------------------------


def _func_signature_text(func: FuncDoc) -> str:
    if func.is_async and func.is_extern:
        prefix = "async extern func"
    elif func.is_async:
        prefix = "async func"
    elif func.is_extern:
        prefix = "extern func"
    else:
        prefix = "func"
    if func.exported:
        prefix = f"export {prefix}"
    tp = _render_type_params(func.type_params, func.type_param_bounds)
    params = ", ".join(
        _render_field(p.name, p.param_type, func.defaults) for p in func.params
    )
    ret = _render_type(func.return_type)
    effects = f" with {', '.join(sorted(func.effects))}" if func.effects else ""
    return f"{prefix} {func.name}{tp}({params}) -> {ret}{effects}"


def _func_doc_to_dict(func: FuncDoc) -> dict[str, Any]:
    examples: list[dict[str, Any]] = []
    for ex in func.examples:
        if ex.output is None:
            entry: dict[str, Any] = {"input": ex.input, "panics": True}
            if ex.panic_message is not None:
                entry["panic_message"] = ex.panic_message
            examples.append(entry)
        else:
            examples.append({"input": ex.input, "output": ex.output})
    return {
        "name": func.name,
        "signature": _func_signature_text(func),
        "exported": func.exported,
        "async": func.is_async,
        "extern": func.is_extern,
        "type_params": list(func.type_params),
        "type_param_bounds": {
            name: list(bounds) for name, bounds in func.type_param_bounds.items()
        },
        "params": [
            {
                "name": p.name,
                "type": _render_type(p.param_type),
                "has_default": p.name in func.defaults,
                "default": func.defaults.get(p.name),
            }
            for p in func.params
        ],
        "return_type": _render_type(func.return_type),
        "effects": sorted(func.effects),
        "inferred_effects": (
            sorted(func.inferred_effects) if func.inferred_effects is not None else None
        ),
        "doc": func.doc_comment,
        "requires": list(func.requires),
        "ensures": list(func.ensures),
        "examples": examples,
    }


def _type_doc_to_dict(tdef: TypeDoc) -> dict[str, Any]:
    variants = [
        {
            "name": variant.name,
            "fields": [
                {
                    "name": field_name,
                    "type": _render_type(field_type),
                    "default": variant.defaults.get(field_name),
                }
                for field_name, field_type in variant.fields
            ],
            "doc": variant.doc_comment,
        }
        for variant in tdef.variants
    ]
    return {
        "name": tdef.name,
        "exported": tdef.exported,
        "type_params": list(tdef.type_params),
        "doc": tdef.doc_comment,
        "variants": variants,
    }


def _type_alias_doc_to_dict(alias: TypeAliasDoc) -> dict[str, Any]:
    return {
        "name": alias.name,
        "exported": alias.exported,
        "type_params": list(alias.type_params),
        "target_type": _render_type(alias.target_type),
        "doc": alias.doc_comment,
    }


def _trait_doc_to_dict(trait: TraitDoc) -> dict[str, Any]:
    return {
        "name": trait.name,
        "doc": trait.doc_comment,
        "methods": [
            {
                "name": method.name,
                "params": [
                    {"name": p.name, "type": _render_type(p.param_type)}
                    for p in method.params
                ],
                "return_type": _render_type(method.return_type),
                "doc": method.doc_comment,
            }
            for method in trait.methods
        ],
    }


def _impl_doc_to_dict(idef: ImplDoc) -> dict[str, Any]:
    return {
        "trait": idef.trait_name,
        "target_type": idef.target_type,
        "doc": idef.doc_comment,
        "methods": [_func_doc_to_dict(method) for method in idef.methods],
    }


def _module_doc_to_dict(module: ModuleDoc) -> dict[str, Any]:
    return {
        "name": module.name,
        "path": module.path,
        "types": [_type_doc_to_dict(t) for t in module.types],
        "type_aliases": [_type_alias_doc_to_dict(a) for a in module.type_aliases],
        "traits": [_trait_doc_to_dict(t) for t in module.traits],
        "impls": [_impl_doc_to_dict(i) for i in module.impls],
        "functions": [_func_doc_to_dict(f) for f in module.functions],
    }


def _render_modules_markdown(modules: list[ModuleDoc], title: str) -> str:
    lines: list[str] = [f"# {title}"]
    for module in modules:
        lines.append("")
        lines.append(f"## Module `{module.name}`")
        if module.types:
            lines.append("")
            lines.append("### Types")
            for tdef in module.types:
                tp = f"[{', '.join(tdef.type_params)}]" if tdef.type_params else ""
                lines.append(f"- `{tdef.name}{tp}`")
                if tdef.doc_comment:
                    lines.append(f"  {tdef.doc_comment}")
                for variant in tdef.variants:
                    lines.append(f"  - `| {variant.signature}`")
                    if variant.doc_comment:
                        lines.append(f"    {variant.doc_comment}")
        if module.type_aliases:
            lines.append("")
            lines.append("### Type Aliases")
            for alias in module.type_aliases:
                tp = f"[{', '.join(alias.type_params)}]" if alias.type_params else ""
                lines.append(
                    f"- `type {alias.name}{tp} = {_render_type(alias.target_type)}`"
                )
                if alias.doc_comment:
                    lines.append(f"  {alias.doc_comment}")
        if module.traits:
            lines.append("")
            lines.append("### Traits")
            for trait in module.traits:
                lines.append(f"- `trait {trait.name}`")
                if trait.doc_comment:
                    lines.append(f"  {trait.doc_comment}")
                for method in trait.methods:
                    params = ", ".join(
                        _render_field(p.name, p.param_type, method.defaults)
                        for p in method.params
                    )
                    lines.append(
                        f"  - `func {method.name}({params}) -> {_render_type(method.return_type)}`"
                    )
                    if method.doc_comment:
                        lines.append(f"    {method.doc_comment}")
        if module.functions:
            lines.append("")
            lines.append("### Functions")
            for func in module.functions:
                lines.append(f"- `{_func_signature_text(func)}`")
                if func.inferred_effects is not None:
                    effects = ", ".join(sorted(func.inferred_effects))
                    lines.append(
                        f"  - Inferred `with {effects}`"
                        if effects
                        else "  - Inferred pure"
                    )
                if func.doc_comment:
                    lines.append(f"  {func.doc_comment}")
                for condition in func.requires:
                    lines.append(f"  - `requires {condition}`")
                for condition in func.ensures:
                    lines.append(f"  - `ensures {condition}`")
    return "\n".join(lines) + "\n"


def _unified_diff(before: str, after: str, label: str) -> str:
    if before == after:
        return ""
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=label,
            tofile=label,
        )
    )


# ---------------------------------------------------------------------------
# JSON-RPC framing helpers
# ---------------------------------------------------------------------------


def _jsonrpc_result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _jsonrpc_error(
    request_id: Any, code: int, message: str, data: Any = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _request_id(message: Mapping[str, Any]) -> str | int | float | None:
    """The message's id, or None when it has none that a reply can carry."""
    request_id = message.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (str, int, float)):
        return None
    if isinstance(request_id, float) and not math.isfinite(request_id):
        return None
    return request_id


def _reject_json_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not valid JSON")


def _tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, indent=2, allow_nan=False),
            }
        ],
        "structuredContent": payload,
        "isError": is_error,
    }


def _read_framed_message(stdin: BinaryIO, max_bytes: int) -> tuple[bytes | None, str]:
    """Read one JSON-RPC payload from *stdin*.

    Returns ``(payload_bytes, mode)`` where ``mode`` is ``"line"`` for
    newline-delimited JSON (standard MCP stdio) or ``"content-length"`` for
    header-framed messages. Returns ``(None, "")`` on EOF. Raises
    ``ValueError`` when the start of the next message cannot be found.
    """
    while True:
        first_line = stdin.readline(max_bytes + 1)
        if not first_line:
            return None, ""
        if len(first_line) > max_bytes:
            raise ValueError(f"Message exceeds maximum size of {max_bytes} bytes")
        stripped = first_line.strip()
        if not stripped:
            continue
        if not _FRAME_HEADER_RE.match(stripped):
            return stripped, "line"

        headers: dict[str, str] = {}
        line = first_line
        while True:
            decoded = line.decode("ascii", errors="strict").strip()
            if not decoded:
                break
            if ":" not in decoded:
                raise ValueError("Malformed header line in stdio stream")
            name, value = decoded.split(":", 1)
            headers[name.strip().lower()] = value.strip()
            line = stdin.readline(max_bytes + 1)
            if not line:
                return None, ""
            if len(line) > max_bytes:
                raise ValueError(
                    f"Header line exceeds maximum size of {max_bytes} bytes"
                )

        raw_length = headers.get("content-length")
        if raw_length is None:
            raise ValueError("Missing Content-Length header")
        content_length = int(raw_length)
        if content_length < 0 or content_length > max_bytes:
            raise ValueError(
                f"Content-Length {content_length} outside allowed range 0..{max_bytes}"
            )
        body = stdin.read(content_length)
        if len(body) < content_length:
            return None, ""
        return body, "content-length"


def _write_framed_message(
    stdout: BinaryIO, payload: dict[str, Any] | list[dict[str, Any]], mode: str
) -> None:
    encoded = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    if mode == "content-length":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stdout.write(header + encoded)
    else:
        stdout.write(encoded + b"\n")
    stdout.flush()


# ---------------------------------------------------------------------------
# Geno MCP Server
# ---------------------------------------------------------------------------


class GenoMcpServer:
    """In-process and stdio MCP server for Geno."""

    def __init__(self, config: McpServerConfig | None = None) -> None:
        cfg = config or McpServerConfig(root=Path.cwd())
        self.root = cfg.root.resolve()
        self.read_only = cfg.read_only
        self.max_message_bytes = cfg.max_message_bytes
        self._tool_handlers: dict[
            str, Callable[[Mapping[str, Any]], dict[str, Any]]
        ] = {
            "geno_check": self._tool_check,
            "geno_fix": self._tool_fix,
            "geno_test": self._tool_test,
            "geno_fmt": self._tool_fmt,
            "geno_constrain": self._tool_constrain,
            "geno_doc": self._tool_doc,
        }

    # --- Workspace path helpers ---------------------------------------------

    def _resolve_path(self, raw_path: str, *, require_exists: bool = True) -> Path:
        if not raw_path or "\x00" in raw_path:
            raise _ToolInputError("Path must be a non-empty string without NUL bytes")
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise _ToolInputError(f"Cannot resolve path {raw_path!r}: {exc}") from exc
        if not resolved.is_relative_to(self.root):
            raise _ToolInputError(
                f"Path {raw_path!r} escapes workspace root {self.root}"
            )
        if require_exists and not resolved.exists():
            raise _ToolInputError(f"Path not found: {raw_path}")
        return resolved

    def _workspace_files(
        self, path: Path, discover: Callable[[Path], list[Path]] = discover_files
    ) -> list[Path]:
        """Validate expanded directory inputs before the first read or write."""
        return list(dict.fromkeys(self._resolve_path(str(p)) for p in discover(path)))

    def _display_path(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    # --- Built-in shipped resources -----------------------------------------

    def _stdlib_files(self) -> dict[str, Path]:
        if not _STDLIB_DIR.is_dir():
            return {}
        return {
            path.stem: path
            for path in sorted(_STDLIB_DIR.glob("*.geno"))
            if path.is_file()
        }

    def _list_resources(self) -> list[dict[str, Any]]:
        resources: list[dict[str, Any]] = [
            {
                "uri": "geno://targets",
                "name": "Geno Supported Targets",
                "description": (
                    "Target profiles, capabilities, and builtin availability "
                    "from geno/targets.toml."
                ),
                "mimeType": "application/toml",
            },
            {
                "uri": "geno://stdlib",
                "name": "Geno Standard Library Index",
                "description": (
                    "Index of shipped Geno standard-library modules with "
                    "parsed function signatures and types."
                ),
                "mimeType": "application/json",
            },
        ]
        for module_name in self._stdlib_files():
            resources.append(
                {
                    "uri": f"geno://stdlib/{module_name}",
                    "name": f"std/{module_name}.geno",
                    "description": f"Source of shipped standard-library module {module_name}.",
                    "mimeType": "text/plain",
                }
            )
        return resources

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "geno://targets":
            if not _TARGETS_PATH.is_file():
                raise _ToolInputError("Shipped targets.toml is unavailable")
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/toml",
                        "text": _TARGETS_PATH.read_text(encoding="utf-8"),
                    }
                ]
            }
        if uri == "geno://stdlib":
            modules: list[dict[str, Any]] = []
            for module_name, path in self._stdlib_files().items():
                source = path.read_text(encoding="utf-8")
                mod_doc = parse_module(source, f"std/{module_name}.geno")
                modules.append(_module_doc_to_dict(mod_doc))
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(
                            {"version": __version__, "modules": modules},
                            indent=2,
                            allow_nan=False,
                        ),
                    }
                ]
            }
        if uri.startswith("geno://stdlib/"):
            module_name = uri[len("geno://stdlib/") :]
            stdlib = self._stdlib_files()
            if module_name in stdlib:
                return {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "text/plain",
                            "text": stdlib[module_name].read_text(encoding="utf-8"),
                        }
                    ]
                }
        raise _ToolInputError(f"Unknown resource URI: {uri}")

    # --- Tool implementations -----------------------------------------------

    def _tool_check(self, args: Mapping[str, Any]) -> dict[str, Any]:
        source, raw_path = _require_source_or_path(args)
        target = _optional_str(args, "target", allowed=VALID_TARGETS)
        modules = _optional_modules(args)
        example_policy = _optional_str(
            args, "example_policy", default="all", allowed=VALID_EXAMPLE_POLICIES
        )
        assert example_policy is not None

        if source is not None:
            filename = _optional_str(args, "filename", default="Main.geno")
            assert filename is not None
            result = check(
                source,
                filename=filename,
                modules=modules,
                target=target,
                example_policy=example_policy,
            )
            return {
                "ok": result.ok,
                "diagnostics": [diag.to_dict() for diag in result.diagnostics],
                "timing": asdict(result.timing),
            }

        assert raw_path is not None
        resolved = self._resolve_path(raw_path)
        result = check_path(str(resolved), modules=modules, target=target)
        return {
            "ok": result.ok,
            "path": self._display_path(resolved),
            "diagnostics": [diag.to_dict() for diag in result.diagnostics],
            "timing": asdict(result.timing),
        }

    def _tool_fix(self, args: Mapping[str, Any]) -> dict[str, Any]:
        source, raw_path = _require_source_or_path(args)
        target = _optional_str(args, "target", allowed=VALID_TARGETS)
        modules = _optional_modules(args)
        max_rounds = _optional_int(
            args,
            "max_rounds",
            default=DEFAULT_MAX_FIX_ROUNDS,
            minimum=1,
            maximum=MAX_FIX_ROUNDS,
        )
        assert max_rounds is not None
        write = _optional_bool(args, "write", default=False)

        if source is not None:
            if write:
                raise _ToolInputError("Argument 'write' requires 'path', not 'source'")
            filename = _optional_str(args, "filename", default="Main.geno")
            assert filename is not None
            result = fix(
                source,
                filename=filename,
                modules=modules,
                target=target,
                max_rounds=max_rounds,
            )
            return {
                "ok": result.check.ok,
                "applied": result.applied,
                "changed": result.source != source,
                "wrote": False,
                "source": result.source,
                "diagnostics": [diag.to_dict() for diag in result.check.diagnostics],
            }

        assert raw_path is not None
        if write and self.read_only:
            raise _ToolInputError("Refusing to write files in read-only mode")
        resolved = self._resolve_path(raw_path)
        if not resolved.is_file():
            raise _ToolInputError(f"Path must be a file for geno_fix: {raw_path}")

        try:
            original = resolved.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise _ToolInputError(f"Cannot read {raw_path}: {exc}") from exc

        # Resolve the imports again after each round: a fix can change them, or
        # remove the syntax error that hid them.
        result = fix(
            original,
            filename=str(resolved),
            max_rounds=max_rounds,
            _check=lambda text: check_path(
                str(resolved), modules=modules, target=target, _source=text
            ),
        )
        changed = result.source != original
        wrote = False
        if write and changed:
            try:
                rewrite_source(resolved, result.source)
            except OSError as exc:
                raise _ToolInputError(f"Cannot write {raw_path}: {exc}") from exc
            wrote = True

        return {
            "ok": result.check.ok,
            "path": self._display_path(resolved),
            "applied": result.applied,
            "changed": changed,
            "wrote": wrote,
            "source": result.source,
            "diagnostics": [diag.to_dict() for diag in result.check.diagnostics],
        }

    def _run_tests_for_target(
        self,
        target_path: Path,
        *,
        filter_pattern: str | None,
        target_name: str | None,
        sandbox_config: Any,
        property_config: PropertyConfig | None,
        backend: str,
        isolated_source: bool = False,
    ) -> SuiteResult | BackendComparison:
        if backend == "all":
            suites = {
                name: self._run_tests_for_target(
                    target_path,
                    filter_pattern=filter_pattern,
                    target_name=target_name,
                    sandbox_config=sandbox_config,
                    property_config=None,
                    backend=name,
                    isolated_source=isolated_source,
                )
                for name in REAL_BACKENDS
            }
            typed_suites = {
                name: suite
                for name, suite in suites.items()
                if isinstance(suite, SuiteResult)
            }
            return BackendComparison(typed_suites, find_divergences(typed_suites))

        manifest: Path | None = None
        if target_path.is_dir():
            manifest = target_path / "geno.toml"
        elif target_path.is_file():
            manifest = target_path.parent / "geno.toml"

        if manifest is not None and manifest.exists():
            project_target = target_path if target_path.is_file() else manifest.parent
            return run_project_test_suite(
                project_target,
                filter_pattern=filter_pattern,
                target=target_name,
                sandbox_config=sandbox_config,
                properties=property_config,
                backend=backend,
            )

        files = (
            discover_files(target_path)
            if isolated_source
            else self._workspace_files(target_path)
        )
        if not files:
            raise _ToolInputError(
                f"No .geno files found in '{self._display_path(target_path)}'"
            )
        return run_test_suite(
            files,
            filter_pattern=filter_pattern,
            target=target_name,
            sandbox_config=sandbox_config,
            properties=property_config,
            backend=backend,
        )

    def _tool_test(self, args: Mapping[str, Any]) -> dict[str, Any]:
        source, raw_path = _require_source_or_path(args)
        filter_pattern = _optional_str(args, "filter")
        target_name = _optional_str(args, "target", allowed=VALID_TARGETS)
        backend = _optional_str(
            args, "backend", default="interpreter", allowed=VALID_TEST_BACKENDS
        )
        assert backend is not None
        properties = _optional_bool(args, "properties", default=False)
        trials = _optional_int(args, "trials", minimum=1, maximum=MAX_PROPERTY_TRIALS)
        seed = _optional_int(args, "seed")
        timeout = _optional_float(
            args,
            "timeout",
            default=DEFAULT_MCP_TEST_TIMEOUT,
            maximum=MAX_MCP_TEST_TIMEOUT,
        )
        max_steps = _optional_int(args, "max_steps", minimum=1)

        if not properties and (trials is not None or seed is not None):
            raise _ToolInputError(
                "Arguments 'trials' and 'seed' require properties=true"
            )
        if properties and backend != "interpreter":
            raise _ToolInputError(
                "Property checks are supported only on backend='interpreter'"
            )

        sandbox_config = default_test_sandbox_config(
            timeout=timeout,
            max_steps=max_steps,
        )
        property_config: PropertyConfig | None = None
        if properties:
            property_config = PropertyConfig(
                trials=DEFAULT_PROPERTY_TRIALS if trials is None else trials,
                seed=DEFAULT_PROPERTY_SEED if seed is None else seed,
            )

        if source is not None:
            with tempfile.TemporaryDirectory(prefix="geno-mcp-test-") as tmp_dir:
                main_file = Path(tmp_dir) / "Main.geno"
                main_file.write_text(source, encoding="utf-8")
                with project_workspace(main_file.parent):
                    outcome = self._run_tests_for_target(
                        main_file,
                        filter_pattern=filter_pattern,
                        target_name=target_name,
                        sandbox_config=sandbox_config,
                        property_config=property_config,
                        backend=backend,
                        isolated_source=True,
                    )
        else:
            assert raw_path is not None
            resolved = self._resolve_path(raw_path)
            outcome = self._run_tests_for_target(
                resolved,
                filter_pattern=filter_pattern,
                target_name=target_name,
                sandbox_config=sandbox_config,
                property_config=property_config,
                backend=backend,
            )

        if isinstance(outcome, BackendComparison):
            return dict(outcome.to_dict())
        return dict(outcome.to_dict(name_backend=backend != "interpreter"))

    def _tool_fmt(self, args: Mapping[str, Any]) -> dict[str, Any]:
        source, raw_path = _require_source_or_path(args)
        check_only = _optional_bool(args, "check", default=False)
        write = _optional_bool(args, "write", default=False)

        if write and check_only:
            raise _ToolInputError("Arguments 'write' and 'check' cannot both be true")
        if source is not None:
            if write:
                raise _ToolInputError("Argument 'write' requires 'path', not 'source'")
            try:
                formatted = format_source(source)
            except FormatError as exc:
                raise _ToolInputError(f"Cannot format source: {exc}") from exc
            changed = formatted != source
            return {
                "ok": not (check_only and changed),
                "changed": changed,
                "formatted": formatted,
                "diff": _unified_diff(source, formatted, "Main.geno"),
            }

        assert raw_path is not None
        if write and self.read_only:
            raise _ToolInputError("Refusing to write files in read-only mode")
        resolved = self._resolve_path(raw_path)
        files = (
            [resolved]
            if resolved.is_file()
            else self._workspace_files(resolved, discover_own_files)
        )
        if not files:
            raise _ToolInputError(f"No .geno files found in '{raw_path}'")

        entries: list[dict[str, Any]] = []
        any_changed = False
        any_wrote = False
        single_formatted: str | None = None

        for filepath in sorted(files):
            label = self._display_path(filepath)
            try:
                original = filepath.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise _ToolInputError(f"Cannot read {label}: {exc}") from exc
            try:
                formatted = format_source(original)
            except FormatError as exc:
                raise _ToolInputError(f"Cannot format {label}: {exc}") from exc

            changed = formatted != original
            wrote_file = False
            if changed:
                any_changed = True
                if write:
                    try:
                        rewrite_source(filepath, formatted)
                    except OSError as exc:
                        raise _ToolInputError(f"Cannot write {label}: {exc}") from exc
                    wrote_file = True
                    any_wrote = True
            if len(files) == 1:
                single_formatted = formatted
            entries.append(
                {
                    "path": label,
                    "changed": changed,
                    "wrote": wrote_file,
                    "diff": _unified_diff(original, formatted, label),
                }
            )

        payload: dict[str, Any] = {
            "ok": not (check_only and any_changed),
            "changed": any_changed,
            "wrote": any_wrote,
            "files": entries,
        }
        if single_formatted is not None:
            payload["formatted"] = single_formatted
        return payload

    def _tool_constrain(self, args: Mapping[str, Any]) -> dict[str, Any]:
        prefix = _require_str(args, "prefix")
        return constrain_prefix(prefix).to_dict()

    def _tool_doc(self, args: Mapping[str, Any]) -> dict[str, Any]:
        source, raw_path = _require_source_or_path(args)
        fmt = _optional_str(args, "format", default="json", allowed=VALID_DOC_FORMATS)
        assert fmt is not None
        title = _optional_str(args, "title", default="Geno Documentation")
        assert title is not None

        if source is not None:
            filename = _optional_str(args, "filename", default="Main.geno")
            assert filename is not None
            try:
                modules = [document_inline_source(source, filename)]
            except (LexerError, ParseError, ParseErrors, RecursionError) as exc:
                raise _ToolInputError(f"Cannot parse source for docs: {exc}") from exc
        else:
            assert raw_path is not None
            resolved = self._resolve_path(raw_path)
            try:
                modules = resolve_doc_modules(str(resolved))
                for module in modules:
                    module.path = self._display_path(Path(module.path))
            except (
                FileNotFoundError,
                ProjectResolutionError,
                ProjectGraphError,
                DependencyGraphError,
                LexerError,
                ParseError,
                ParseErrors,
                OSError,
                ValueError,
                RecursionError,
            ) as exc:
                raise _ToolInputError(
                    f"Cannot extract docs for {raw_path}: {exc}"
                ) from exc

        if not modules:
            raise _ToolInputError("No Geno files found")

        if fmt == "json":
            return {
                "format": "json",
                "module_count": len(modules),
                "modules": [_module_doc_to_dict(mod) for mod in modules],
            }
        if fmt == "markdown":
            return {
                "format": "markdown",
                "module_count": len(modules),
                "markdown": _render_modules_markdown(modules, title),
            }
        return {
            "format": "html",
            "module_count": len(modules),
            "html": generate_html(modules, title=title),
        }

    # --- JSON-RPC / MCP request dispatch ------------------------------------

    def _handle_initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
            protocol_version = requested
        else:
            protocol_version = DEFAULT_PROTOCOL_VERSION
        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
            },
            "serverInfo": {
                "name": "geno",
                "version": __version__,
            },
            "instructions": _SERVER_INSTRUCTIONS,
        }

    def _handle_tools_call(
        self, request_id: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str):
            return _jsonrpc_error(
                request_id, JSONRPC_INVALID_PARAMS, "Tool 'name' must be a string"
            )
        handler = self._tool_handlers.get(name)
        if handler is None:
            return _jsonrpc_error(
                request_id, JSONRPC_INVALID_PARAMS, f"Unknown tool: {name}"
            )
        raw_args = params.get("arguments", {})
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, Mapping):
            return _jsonrpc_error(
                request_id,
                JSONRPC_INVALID_PARAMS,
                "Tool 'arguments' must be a JSON object",
            )

        # Redirect stdout while executing tools so stray prints can never
        # corrupt the JSON-RPC framing on stdout.
        stdout_sink = io.StringIO()
        try:
            with (
                contextlib.redirect_stdout(stdout_sink),
                project_workspace(self.root),
            ):
                payload = handler(raw_args)
        except _ToolInputError as exc:
            return _jsonrpc_result(
                request_id,
                _tool_result({"error": str(exc)}, is_error=True),
            )
        except (OSError, ValueError, RuntimeError, RecursionError) as exc:
            return _jsonrpc_result(
                request_id,
                _tool_result({"error": str(exc)}, is_error=True),
            )
        return _jsonrpc_result(request_id, _tool_result(payload, is_error=False))

    def _handle_resources_read(
        self, request_id: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            return _jsonrpc_error(
                request_id, JSONRPC_INVALID_PARAMS, "Resource 'uri' must be a string"
            )
        try:
            result = self._read_resource(uri)
        except _ToolInputError as exc:
            return _jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc))
        return _jsonrpc_result(request_id, result)

    def handle_message(self, message: object) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC message.

        Returns a JSON-RPC response dict, or ``None`` for notifications and
        for responses.
        """
        if not isinstance(message, Mapping):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Invalid Request")
        if message.get("jsonrpc") != "2.0":
            return _jsonrpc_error(
                _request_id(message),
                JSONRPC_INVALID_REQUEST,
                "JSON-RPC version must be '2.0'",
            )
        if "method" not in message and ("result" in message or "error" in message):
            return None  # A response; this server sends no requests to answer.
        method = message.get("method")
        if not isinstance(method, str):
            return _jsonrpc_error(
                _request_id(message),
                JSONRPC_INVALID_REQUEST,
                "Request 'method' must be a string",
            )

        # Notifications carry no "id" member and must not receive a response.
        if "id" not in message:
            return None

        request_id = _request_id(message)
        if request_id is None and message["id"] is not None:
            return _jsonrpc_error(
                None,
                JSONRPC_INVALID_REQUEST,
                "Request 'id' must be a string or a finite number",
            )
        raw_params = message.get("params", {})
        if raw_params is None:
            raw_params = {}
        if not isinstance(raw_params, Mapping):
            return _jsonrpc_error(
                request_id, JSONRPC_INVALID_PARAMS, "Request 'params' must be an object"
            )

        if method == "initialize":
            return _jsonrpc_result(request_id, self._handle_initialize(raw_params))
        if method == "ping":
            return _jsonrpc_result(request_id, {})
        if method == "tools/list":
            return _jsonrpc_result(request_id, {"tools": list(_TOOL_DEFINITIONS)})
        if method == "tools/call":
            return self._handle_tools_call(request_id, raw_params)
        if method == "resources/list":
            return _jsonrpc_result(request_id, {"resources": self._list_resources()})
        if method == "resources/read":
            return self._handle_resources_read(request_id, raw_params)

        return _jsonrpc_error(
            request_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}"
        )

    def _reply_to(self, message: object) -> dict[str, Any] | None:
        """``handle_message``, answering an unexpected failure with an error."""
        try:
            return self.handle_message(message)
        except Exception as exc:  # Boundary: one request must not end the server.
            request_id = _request_id(message) if isinstance(message, Mapping) else None
            return _jsonrpc_error(
                request_id,
                JSONRPC_INTERNAL_ERROR,
                f"Internal error: {type(exc).__name__}: {exc}",
            )

    def _reply_to_payload(
        self, raw_bytes: bytes
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Decode one framed payload, a message or a batch, and answer it."""
        try:
            decoded = json.loads(
                raw_bytes.decode("utf-8"), parse_constant=_reject_json_constant
            )
        # ValueError covers bad UTF-8, bad JSON and an integer above Python's
        # digit limit; RecursionError is nesting too deep for the decoder.
        except (ValueError, RecursionError) as exc:
            return _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc}")
        if not isinstance(decoded, list) or not decoded:
            return self._reply_to(decoded)
        replies = [self._reply_to(message) for message in decoded]
        return [reply for reply in replies if reply is not None] or None

    def serve_stdio(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        """Serve MCP JSON-RPC requests from *stdin* and write replies to *stdout*."""
        last_mode = "line"
        while True:
            try:
                raw_bytes, mode = _read_framed_message(stdin, self.max_message_bytes)
            except (ValueError, UnicodeDecodeError) as exc:
                try:
                    _write_framed_message(
                        stdout,
                        _jsonrpc_error(None, JSONRPC_PARSE_ERROR, str(exc)),
                        last_mode,
                    )
                except BrokenPipeError:
                    pass
                # Framing is no longer synchronized after an oversized or malformed header.
                break
            if raw_bytes is None:
                break
            last_mode = mode
            response = self._reply_to_payload(raw_bytes)
            if response is not None:
                try:
                    _write_framed_message(stdout, response, mode)
                except BrokenPipeError:
                    break


def start_mcp_server(
    *,
    root: str | Path | None = None,
    read_only: bool = False,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> None:
    """Start the Geno MCP server over stdio."""
    import sys

    root_path = Path(root) if root is not None else Path.cwd()
    if not root_path.exists() or not root_path.is_dir():
        raise ValueError(f"MCP root directory does not exist: {root_path}")
    server = GenoMcpServer(McpServerConfig(root=root_path, read_only=read_only))
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer
    server.serve_stdio(in_stream, out_stream)
