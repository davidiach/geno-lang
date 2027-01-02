"""
Geno Embedding API
===================

High-level API for embedding Geno in host applications and agent runtimes.

    import geno
    result = geno.run("func main() -> Int\\n  return 42\\nend func")
    print(result.value)   # 42
    print(result.ok)      # True
"""

from __future__ import annotations

import logging
import math
import operator
import os
import re
import time
import warnings
from dataclasses import asdict, dataclass, field, replace
from itertools import pairwise
from numbers import Number
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    AbstractSet,
    Any,
    Callable,
    Collection,
    Mapping,
    Union,
    cast,
)

from .builtin_registry import allowed_gated_builtins
from .capabilities import normalize_capability_values
from .dependency_graph import DependencyGraphError
from .diagnostics import ContractDetails, Diagnostic, ErrorCode, GenoStack, Severity
from .entrypoint import (
    EntrypointResultKind,
    classify_entrypoint_result,
    require_entrypoint,
)
from .execution_limits import (
    DEFAULT_INTERPRETER_MAX_STEPS,
    DEFAULT_MAX_RECURSION_DEPTH,
    FrontEndTimeout,
    deep_nesting_message,
    front_end_deadline,
)
from .lexer import LexerError
from .manifest import module_example_policy
from .parser_base import (
    SYNTAX_ERRORS,
    ParseError,
    ParseErrors,
    raise_syntax_errors,
)
from .project_graph import (
    ProjectGraphError,
    explain_unknown_module,
    module_display_name,
    module_source_label,
)
from .project_resolution import (
    ProjectResolutionError,
    describe_project_resolution_error,
    resolve_project_context,
)
from .tokens import SourceLocation
from .types import FloatType, IntType, ListType, OptionType, ResultType, StringType

if TYPE_CHECKING:
    from .ast_nodes import Program
    from .constraints import AllowedNext
    from .interpreter import Interpreter
from .values import RuntimeLimitError, value_to_json

logger = logging.getLogger(__name__)

_STDLIB_DIR = Path(__file__).resolve().parent / "std"
_MODULE_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")

_SENSITIVE_ENV_NAMES = frozenset(
    {
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GENO_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
    }
)
_SENSITIVE_ENV_PREFIXES = (
    "AWS_",
    "AZURE_",
    "GCP_",
    "GCLOUD_",
    "GOOGLE_",
)
# Suffixes for secret names that carry no substring below (e.g. FOO_KEY,
# FOO_PWD). Names ending in _PASSWORD/_PASSWD/_PASSPHRASE/_SECRET/_TOKEN are
# already covered by the corresponding substrings, so they are not repeated.
_SENSITIVE_ENV_SUFFIXES = (
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_KEY",
    "_PASS",
    "_PWD",
)
# Substrings catch merged-word secrets that carry no delimiting underscore
# (e.g. PGPASSWORD, MYSQLPASSWORD) and whole-word names (PASSWORD, TOKEN,
# SECRET). This is a deny-side safety net, so over-matching only fails closed —
# a genuinely non-secret name that happens to contain one of these must be
# added to the explicit allow-list.
_SENSITIVE_ENV_SUBSTRINGS = (
    "APIKEY",
    "CONNECTION_STRING",
    "DATABASE_URL",
    "DB_URL",
    "PASSPHRASE",
    "PASSWD",
    "PASSWORD",
    "PRIVATE_KEY",
    "SECRET",
    "TOKEN",
)

# =============================================================================
# Configuration
# =============================================================================


@dataclass
class RunConfig:
    """Configuration for geno.run().

    Attributes:
        timeout: Maximum wall-clock seconds for the run, which includes
            parsing and checking the program (None = no limit).
                 In the embedding API this is enforced cooperatively by the
                 interpreter; host callbacks are not preempted mid-call.
        max_steps: Maximum interpreter steps (None = no cooperative step limit).
        max_recursion_depth: Maximum call stack depth.
        max_output_length: Maximum characters of captured print output.
        max_collection_size: Maximum size for strings and collections.
        max_integer_bits: Maximum bit length for integer arithmetic results.
        capabilities: Only these capability builtins are installed.
                      None is treated as an empty set for fail-closed defaults.
        env_allowed_names: Optional exact environment-variable names that may
                           be read when the env capability is granted. ``None``
                           preserves legacy unrestricted env behavior for
                           non-hosted embedding API callers; an empty set denies
                           all env reads unless a prefix below matches.
        env_allowed_prefixes: Optional environment-variable name prefixes that
                              may be read when the env capability is granted.
                              Sensitive names are still denied unless explicitly
                              listed in ``env_allowed_names``.
        host_callbacks: Map of builtin names to host-provided callables.
                        Used for fs_read_text, http_fetch, etc.
        modules: Map of module names to Geno source code strings.
                 Used for in-memory module resolution with ``import`` statements.
                 When combined with ``run_path()``, explicit modules override
                 filesystem-resolved project/dependency modules of the same name.
        target: Optional target for builtin availability checking.
                ``run_path()`` uses this explicit value when provided;
                otherwise it honors the nearest project's ``geno.toml`` targets.
                Multi-target manifests are prechecked against every declared
                target; execution uses the first declared target because a
                single run can only use one runtime profile.
        check_examples: Whether to verify example clauses at runtime.
        example_policy: Which functions need an example clause: ``"all"``,
                        ``"exported"`` or ``"off"``. ``None`` means the
                        project's ``[checks] examples`` for ``run_path()`` and
                        ``"all"`` otherwise.
        monitoring_hook: Optional callback that receives a normalized
                         ``geno.monitoring.RunMetrics`` payload after every
                         ``geno.run()`` completion, including parse/type/runtime
                         failures.

    Note:
        ``RunConfig`` executes through the in-process interpreter. OS-backed
        process limits such as memory bytes, CPU seconds, file size, and
        process/thread count are intentionally unavailable here; callers that
        need those limits should use ``geno.sandbox.ProcessSandboxConfig`` with
        ``run_in_process()`` or ``SandboxConfig`` with ``run_sandboxed()``.
    """

    timeout: float | None = 5.0
    max_steps: int | None = DEFAULT_INTERPRETER_MAX_STEPS
    max_recursion_depth: int = DEFAULT_MAX_RECURSION_DEPTH
    max_output_length: int = 100_000
    max_collection_size: int = 10_000_000
    max_integer_bits: int = 33_219
    capabilities: set[str] | None = None
    env_allowed_names: AbstractSet[str] | None = None
    env_allowed_prefixes: AbstractSet[str] | None = None
    host_callbacks: dict[str, Callable] | None = None
    """Map of builtin names to host-provided callables.

    IMPORTANT: Host callbacks run as trusted code inside the interpreter.
    They are NOT subject to the execution timeout. A blocking callback
    will stall the entire run. Implementers must enforce their own
    timeouts for I/O operations.
    """
    modules: dict[str, str] | None = None
    target: str | None = None
    check_examples: bool = True
    example_policy: str | None = None
    monitoring_hook: Callable[[Any], None] | None = None
    allow_ffi: bool = False
    """Allow ``capabilities`` to grant ``ffi`` (proposal 0025).

    An extern function runs host Python code in this process, outside every
    limit this API enforces. Granting ``ffi`` therefore needs this explicit
    opt-in as well; use it for trusted code only.
    """

    def __post_init__(self) -> None:
        if self.timeout is not None and (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not math.isfinite(self.timeout)
            or self.timeout <= 0
        ):
            raise ValueError(
                "RunConfig.timeout must be a positive finite number or None"
            )
        if self.max_steps is not None and (
            isinstance(self.max_steps, bool)
            or not isinstance(self.max_steps, int)
            or self.max_steps <= 0
        ):
            raise ValueError("RunConfig.max_steps must be a positive integer or None")
        if (
            isinstance(self.max_recursion_depth, bool)
            or not isinstance(self.max_recursion_depth, int)
            or self.max_recursion_depth <= 0
        ):
            raise ValueError("RunConfig.max_recursion_depth must be a positive integer")
        if (
            isinstance(self.max_output_length, bool)
            or not isinstance(self.max_output_length, int)
            or self.max_output_length < 0
        ):
            raise ValueError(
                "RunConfig.max_output_length must be a non-negative integer"
            )
        if (
            isinstance(self.max_collection_size, bool)
            or not isinstance(self.max_collection_size, int)
            or self.max_collection_size < 0
        ):
            raise ValueError(
                "RunConfig.max_collection_size must be a non-negative integer"
            )
        if (
            isinstance(self.max_integer_bits, bool)
            or not isinstance(self.max_integer_bits, int)
            or self.max_integer_bits <= 0
        ):
            raise ValueError("RunConfig.max_integer_bits must be a positive integer")
        if self.capabilities is not None:
            self.capabilities = normalize_capability_values(self.capabilities)
            if "ffi" in self.capabilities and self.allow_ffi is not True:
                raise ValueError(
                    "RunConfig.capabilities grants 'ffi', which lets extern "
                    "functions run host code outside this API's limits; set "
                    "RunConfig(allow_ffi=True) as well, for trusted code only"
                )
        self.env_allowed_names = _normalize_env_policy_values(
            self.env_allowed_names,
            "RunConfig.env_allowed_names",
        )
        self.env_allowed_prefixes = _normalize_env_policy_values(
            self.env_allowed_prefixes,
            "RunConfig.env_allowed_prefixes",
        )
        if self.host_callbacks:
            all_gated = _all_gated_builtin_names()
            for name in self.host_callbacks:
                if name not in all_gated:
                    # A callback keyed to an unknown builtin (typically a typo)
                    # would be silently ignored, so the embedder's interception
                    # never takes effect — a security footgun. Fail at config
                    # construction, consistent with the other field validation
                    # here (M-06).
                    raise ValueError(
                        f"RunConfig.host_callbacks entry {name!r} is not a "
                        "capability-gated builtin. Valid names: "
                        f"{', '.join(sorted(all_gated))}"
                    )


_ALL_GATED_BUILTINS: frozenset[str] | None = None


def _all_gated_builtin_names() -> frozenset[str]:
    """Return every capability-gated builtin name (cached; CAPABILITY_MAP is a
    module constant so the flattened set is derived once per process)."""
    global _ALL_GATED_BUILTINS
    if _ALL_GATED_BUILTINS is None:
        from .builtin_registry import CAPABILITY_MAP

        _ALL_GATED_BUILTINS = frozenset(
            b for names in CAPABILITY_MAP.values() for b in names
        )
    return _ALL_GATED_BUILTINS


def _normalize_env_policy_values(
    values: AbstractSet[str] | None,
    field_name: str,
) -> frozenset[str] | None:
    if values is None:
        return None
    if isinstance(values, str):
        raise ValueError(f"{field_name} must be a collection of non-empty strings")
    try:
        normalized = frozenset(values)
    except TypeError as exc:
        raise ValueError(
            f"{field_name} must be a collection of non-empty strings"
        ) from exc
    if any(not isinstance(item, str) or item == "" for item in normalized):
        raise ValueError(f"{field_name} must contain only non-empty strings")
    return normalized


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class Timing:
    """Phase timings in milliseconds."""

    total_ms: float = 0.0
    lex_ms: float = 0.0
    parse_ms: float = 0.0
    typecheck_ms: float = 0.0
    run_ms: float = 0.0


@dataclass
class RunResult:
    """
    Result of geno.run().

    Attributes:
        ok: True if execution completed without errors.
        value: The return value of main() (JSON-serializable).
        value_raw: The raw Python value before JSON conversion.
        output: Captured stdout from print() calls.
        diagnostics: List of structured diagnostics (errors/warnings).
        timing: Per-phase timing breakdown.
        steps_used: Number of interpreter steps consumed.
        entrypoint_kind: How an executable host would treat ``main``'s declared
            result.  Reported so a caller that *is* a process boundary, such as
            ``geno run``, can derive an exit status without resolving the
            program a second time.  It describes the program, not this call:
            ``value`` and ``value_raw`` are always the raw result, and this API
            never terminates the host whatever the classification says.
    """

    ok: bool
    value: Any = None
    value_raw: Any = None
    output: str = ""
    diagnostics: list[Diagnostic] = field(default_factory=list)
    timing: Timing = field(default_factory=Timing)
    steps_used: int = 0
    entrypoint_kind: EntrypointResultKind | None = None


@dataclass
class CheckResult:
    """
    Result of geno.check().

    Attributes:
        ok: True if source passes lexing, parsing, and type checking.
        diagnostics: List of structured diagnostics.
        timing: Per-phase timing breakdown.
    """

    ok: bool
    diagnostics: list[Diagnostic] = field(default_factory=list)
    timing: Timing = field(default_factory=Timing)


@dataclass
class FixResult:
    """
    Result of geno.fix().

    Attributes:
        source: The source with every applied fix.
        applied: How many fixes were applied.
        check: The check of ``source``; ``check.ok`` says whether the fixes
            resolved every error.
    """

    source: str
    applied: int
    check: CheckResult


@dataclass(frozen=True)
class ConstraintResult:
    """Result of geno.constrain_prefix()."""

    allowed_next: AllowedNext
    valid: bool
    error: str | None = None
    unclosed_blocks: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the constraint result."""
        return {
            "valid": self.valid,
            "error": self.error,
            "unclosed_blocks": list(self.unclosed_blocks),
            "allowed_next": asdict(self.allowed_next),
        }


# =============================================================================
# Internal Helpers
# =============================================================================


def _make_diagnostic(exc, default_code: ErrorCode) -> Diagnostic:
    """Create a Diagnostic from a Geno exception.

    A runtime failure also carries its bounded Geno stack and, for a
    contract failure, the clause details (proposal 0018).
    """
    return Diagnostic(
        code=getattr(exc, "error_code", None) or default_code,
        message=getattr(exc, "message", str(exc)),
        severity=Severity.ERROR,
        location=getattr(exc, "location", None),
        fixes=tuple(getattr(exc, "fixes", ())),
        stack=_runtime_stack(exc),
        contract=_contract_details(exc),
    )


def _runtime_diagnostic(exc: BaseException, default_code: ErrorCode) -> Diagnostic:
    """A runtime-failure diagnostic, with ``std/`` display paths.

    A failure inside the standard library is located as
    ``std/<Name>.geno``, as text reports show it, so an envelope never names
    the installed library's host path (proposal 0018).
    """
    from .runtime_report import display_location

    diagnostic = _make_diagnostic(exc, default_code)
    location = display_location(diagnostic.location)
    if location is diagnostic.location:
        return diagnostic
    return replace(diagnostic, location=location)


def _runtime_stack(exc: BaseException) -> GenoStack | None:
    """The bounded Geno stack a runtime failure captured, if any.

    Frame locations use the ``std/<Name>.geno`` display, as text reports do.
    """
    if getattr(exc, "geno_stack", None) is None:
        return None
    from .runtime_report import display_stack, stack_of

    return display_stack(stack_of(exc))


def _contract_details(exc: BaseException) -> ContractDetails | None:
    """The structured details of a contract failure, if *exc* is one."""
    from .values import ContractViolationError

    if not isinstance(exc, ContractViolationError):
        return None
    if exc.clause is None or exc.reason is None or exc.clause_index is None:
        return None
    return ContractDetails(
        clause=exc.clause,
        reason=exc.reason,
        clause_index=exc.clause_index,
        function=exc.function,
        clause_text=exc.clause_text,
        arguments=tuple(exc.arguments or ()),
        result=exc.result_display if exc.clause == "ensures" else None,
        checked_values=tuple(exc.checked_values or ()),
    )


def _limit_diagnostic(exc: BaseException, code: ErrorCode, message: str) -> Diagnostic:
    """A resource-limit diagnostic, with the location and stack it carries."""
    from .runtime_report import display_location

    location = getattr(exc, "location", None)
    return Diagnostic(
        code=code,
        message=message,
        severity=Severity.ERROR,
        location=display_location(location)
        if isinstance(location, SourceLocation)
        else None,
        stack=_runtime_stack(exc),
    )


def _in_memory_modules(
    path: str, modules: Mapping[str, str] | None
) -> dict[str | Path, str]:
    """The supplied modules that no file next to *path* backs, by sibling path.

    An import of one still has to resolve while the project is read from disk.
    """
    base_dir = Path(path).resolve().parent
    return {
        file_path: source
        for name, source in (modules or {}).items()
        if not os.path.isfile(file_path := base_dir / f"{name}.geno")
    }


def _project_parse_diagnostics(
    exc: Exception, in_memory: Collection[str | Path] = ()
) -> list[Diagnostic]:
    """Render a syntax error raised while resolving a project.

    Project resolution parses every module in the dependency graph, so a lexer
    or parser error in any of them escapes from ``resolve_project_context``
    rather than from the entrypoint parse each caller already guards. That left
    it uncaught: ``--json`` wrote no JSON at all and let a Python traceback
    reach stderr, which is the one output shape an agent harness cannot read.
    """
    errors = exc.errors if isinstance(exc, ParseErrors) else [exc]
    # No file backs a module that was only supplied in memory.
    in_memory_names = {str(path): f"<module:{Path(path).stem}>" for path in in_memory}
    diagnostics = []
    for err in errors:
        diagnostic = _make_diagnostic(
            err,
            ErrorCode.LEX_UNEXPECTED_CHAR
            if isinstance(err, LexerError)
            else ErrorCode.PARSE_UNEXPECTED_TOKEN,
        )
        location = diagnostic.location
        if location is not None and location.filename in in_memory_names:
            location = SourceLocation(
                location.line, location.column, in_memory_names[location.filename]
            )
            diagnostic = replace(diagnostic, location=location)
        diagnostics.append(diagnostic)
    return diagnostics


def _source_parse_diagnostics(
    exc: Exception, modules: Mapping[str, str] | None
) -> list[Diagnostic]:
    """Render a source's syntax error with those of the caller's modules."""
    diagnostics = _project_parse_diagnostics(exc)
    try:
        _parse_modules(dict(modules or {}))
    except SYNTAX_ERRORS as error:
        diagnostics.extend(_project_parse_diagnostics(error))
    except (ValueError, RecursionError):
        pass  # Reported once the source parses.
    return diagnostics


def _make_config_diagnostic(message: str) -> Diagnostic:
    """Create a diagnostic for project/target configuration errors."""
    return Diagnostic(
        code=ErrorCode.PROJECT_RESOLUTION_ERROR,
        message=message,
        severity=Severity.ERROR,
    )


def _front_end_error_text(exc: Exception, filename: str) -> str:
    """The message of a configuration error, or of a program nested too deeply."""
    if isinstance(exc, RecursionError):
        return deep_nesting_message(filename)
    return str(exc)


def _prefix_diagnostics_for_target(
    diagnostics: list[Diagnostic],
    target: str,
    *,
    enabled: bool,
) -> list[Diagnostic]:
    """Prefix diagnostics when a multi-target pass needs target attribution."""
    if not enabled:
        return diagnostics
    return [
        Diagnostic(
            code=diag.code,
            message=f"[{target}] {diag.message}",
            severity=diag.severity,
            location=diag.location,
            fixes=diag.fixes,
        )
        for diag in diagnostics
    ]


def _module_filename(name: str, source: str) -> str:
    if not _MODULE_NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid module name {name!r}: expected a simple PascalCase identifier"
        )
    stdlib_path = (_STDLIB_DIR / f"{module_display_name(name)}.geno").resolve()
    if not stdlib_path.is_relative_to(_STDLIB_DIR):
        raise ValueError(f"Invalid module name {name!r}")
    try:
        if stdlib_path.is_file() and stdlib_path.read_text(encoding="utf-8") == source:
            return str(stdlib_path)
    except OSError:
        pass
    return f"<module:{module_source_label(name)}>"


def _imported_module_names(source: str) -> list[str]:
    """The modules *source* imports or re-exports, found without parsing it."""
    from .lexer import Lexer
    from .tokens import TokenType

    if "import" not in source:
        return []
    try:
        tokens = Lexer(source).tokenize()
    except LexerError:
        return []  # reported when the module is parsed
    return [
        name.value
        for keyword, name in pairwise(tokens)
        if keyword.type is TokenType.IMPORT and name.type is TokenType.TYPE_IDENTIFIER
    ]


def _with_stdlib_modules(
    program: Program, modules: dict[str, str] | None
) -> dict[str, str]:
    """Add the standard-library modules *program* imports and *modules* lacks.

    ``geno run`` and ``geno check`` resolve ``import List`` from ``geno/std``;
    the embedding API does the same, so a program means the same thing in
    both. Modules the caller supplies win over the standard library. A module
    found in neither place is absent, so its import is an error.
    """
    from .ast_nodes import ImportStatement

    pending = [
        defn.module_name
        for defn in program.definitions
        if isinstance(defn, ImportStatement)
    ]
    merged = dict(modules or {})
    visited: set[str] = set()
    while pending:
        name = pending.pop()
        if name in visited or not _MODULE_NAME_RE.fullmatch(name):
            continue
        visited.add(name)
        if name in merged:
            # The caller's module wins, but its own imports still resolve.
            source = merged[name]
        else:
            path = _STDLIB_DIR / f"{name}.geno"
            if not os.path.isfile(path):
                continue
            source = path.read_text(encoding="utf-8")
            merged[name] = source
        pending.extend(_imported_module_names(source))
    return merged


def _parse_modules(modules: dict[str, str]) -> dict[str, Program]:
    """Parse module source strings into Program ASTs.

    Args:
        modules: Map of module names to Geno source strings.

    Returns:
        Map of module names to parsed Program ASTs.

    Raises:
        ParseError/LexerError on invalid module source.
    """
    from .lexer import Lexer
    from .parser import Parser

    parsed: dict[str, Program] = {}
    broken: list[LexerError | ParseError | ParseErrors] = []
    for name, source in modules.items():
        filename = _module_filename(name, source)
        try:
            tokens = Lexer(source, filename).tokenize()
            parsed[name] = Parser(tokens, source).parse_program()
        except SYNTAX_ERRORS as error:
            broken.append(error)
    raise_syntax_errors(broken)
    return parsed


def _check_modules(
    parsed_modules: Mapping[str, Program],
    target_profile: Any,
    example_policy: str | None,
    module_policies: Mapping[str, str] | None = None,
    *,
    entrypoint: str | None = None,
    declared_entrypoint: bool = True,
) -> Mapping[str, Any]:
    """Check each module's body; return what a program that imports them needs.

    Modules are checked dependencies first, each against the summaries of the
    modules checked before it, as ``check_project_graph`` does for a project,
    so a function without a `with` clause exports the effects it infers (spec
    3.5). When the imports form a cycle, every module is checked against the
    others' unchecked programs instead, which reports the cycle.
    ``module_policies`` holds the example policy of installed dependencies.
    ``entrypoint`` names the module that is the program, if it is one of them.
    """
    from .dependency_graph import _extract_imports, _topological_sort
    from .typechecker import TypeChecker, check_each_module

    imports = {name: _extract_imports(ast) for name, ast in parsed_modules.items()}
    order = _topological_sort(imports)
    if len(order) != len(parsed_modules):
        for mod_name, mod_ast in parsed_modules.items():
            other_mods = {k: v for k, v in parsed_modules.items() if k != mod_name}
            TypeChecker(
                target_profile=target_profile, example_policy=example_policy
            ).check_program(mod_ast, modules=other_mods or None, is_entrypoint=False)
        return parsed_modules
    summaries: dict[str, Any] = {}

    def check_module(mod_name: str) -> None:
        mod_ast = parsed_modules[mod_name]
        mod_checker = TypeChecker(
            target_profile=target_profile,
            example_policy=module_example_policy(
                example_policy, (module_policies or {}).get(mod_name)
            ),
        )
        mod_checker.check_program(
            mod_ast,
            # Even empty: the first module's own imports must still resolve.
            modules=dict(summaries),
            is_entrypoint=mod_name == entrypoint,
            declared_entrypoint=declared_entrypoint,
            module_name=mod_name,
        )
        summaries[mod_name] = mod_checker._build_module_import_summary(
            mod_ast, mod_name
        )

    check_each_module(order, imports, check_module)
    return summaries


def _finalize_timing(
    timing: Timing, phase_attr: str, t_phase: float, t0: float
) -> None:
    """Record phase timing and total elapsed time."""
    setattr(timing, phase_attr, (time.perf_counter() - t_phase) * 1000)
    timing.total_ms = (time.perf_counter() - t0) * 1000


def _allowed_gated_builtins(capabilities: set[str] | None) -> set[str]:
    """Return gated builtin names allowed by the provided capabilities.

    Returns an empty set when ``capabilities`` is ``None`` (fail-closed).
    """
    return cast(set[str], allowed_gated_builtins(capabilities))


def _env_policy_configured(cfg: RunConfig) -> bool:
    return cfg.env_allowed_names is not None or cfg.env_allowed_prefixes is not None


def _is_sensitive_env_name(name: str) -> bool:
    upper_name = name.upper()
    return (
        upper_name in _SENSITIVE_ENV_NAMES
        or any(upper_name.startswith(prefix) for prefix in _SENSITIVE_ENV_PREFIXES)
        or any(upper_name.endswith(suffix) for suffix in _SENSITIVE_ENV_SUFFIXES)
        or any(part in upper_name for part in _SENSITIVE_ENV_SUBSTRINGS)
    )


def _env_name_allowed_by_policy(name: str, cfg: RunConfig) -> bool:
    allowed_names = cfg.env_allowed_names or frozenset()
    allowed_prefixes = cfg.env_allowed_prefixes or frozenset()
    if name in allowed_names:
        return True
    if _is_sensitive_env_name(name):
        return False
    return any(name.startswith(prefix) for prefix in allowed_prefixes)


def _emit_monitoring_hook(cfg: RunConfig, result: RunResult) -> RunResult:
    """Emit a normalized run metrics payload without affecting run semantics."""
    if cfg.monitoring_hook is None:
        return result

    from .monitoring import RunMetrics

    try:
        cfg.monitoring_hook(RunMetrics.from_run_result(result))
    except Exception as exc:
        warnings.warn(
            f"RunConfig.monitoring_hook raised {exc.__class__.__name__}: {exc}",
            RuntimeWarning,
            stacklevel=2,
        )
    return result


def _remap_module_diagnostic_locations(
    diagnostics: list[Diagnostic],
    module_paths: dict[str, str],
    overlay_modules: Mapping[str, str] | None = None,
    *,
    from_file: bool = False,
) -> list[Diagnostic]:
    """Replace synthetic ``<module:Name>`` locations with real file paths.

    Explicit module-string overlays keep synthetic module locations because
    their source is in-memory only and may not match any on-disk file.
    ``overlay_modules`` maps each overlay's effective module key back to the
    user-facing overlay name, so overlays resolved onto internal graph keys
    surface under the name the caller supplied. ``from_file`` is as in
    ``explain_unknown_module``.
    """
    preserved = {
        module_source_label(key): name for key, name in (overlay_modules or {}).items()
    }
    paths = {module_source_label(key): path for key, path in module_paths.items()}

    def remap(location: SourceLocation | None) -> SourceLocation | None:
        if (
            location is None
            or not location.filename.startswith("<module:")
            or not location.filename.endswith(">")
        ):
            return location
        module_name = location.filename[len("<module:") : -1]
        if module_name in preserved:
            display_name = preserved[module_name]
            if display_name == module_name:
                return location
            filename = f"<module:{display_name}>"
        else:
            path = paths.get(module_name)
            if path is None:
                return location
            filename = path
        return SourceLocation(location.line, location.column, filename)

    remapped: list[Diagnostic] = []
    for diagnostic in diagnostics:
        location = remap(diagnostic.location)
        if location is not None:
            message = explain_unknown_module(
                diagnostic.message, location.filename, from_file=from_file
            )
            if message != diagnostic.message:
                diagnostic = replace(
                    diagnostic,
                    message=message,
                    code=ErrorCode.PROJECT_RESOLUTION_ERROR
                    if from_file
                    else diagnostic.code,
                )
        stack = diagnostic.stack
        if stack is not None:
            from .runtime_report import display_location, display_stack

            frames = tuple(
                replace(frame, location=remap(frame.location)) for frame in stack.frames
            )
            if frames != stack.frames:
                stack = replace(stack, frames=frames)
            # A runtime failure keeps the ``std/<Name>.geno`` display for a
            # module that resolved to the standard library.
            location = display_location(location)
            stack = display_stack(stack)
        if location is diagnostic.location and stack is diagnostic.stack:
            remapped.append(diagnostic)
        else:
            # ``replace`` keeps every other field (fixes, contract, ...).
            remapped.append(replace(diagnostic, location=location, stack=stack))
    return remapped


# =============================================================================
# Public API
# =============================================================================


def _front_end_timeout_diagnostic(cfg: RunConfig) -> Diagnostic:
    return Diagnostic(
        code=ErrorCode.SANDBOX_TIMEOUT,
        message=(
            f"Execution timed out after {cfg.timeout} seconds, while the program "
            "was being parsed and checked"
        ),
        severity=Severity.ERROR,
    )


def _run_front_end(
    source: str,
    filename: str,
    cfg: RunConfig,
    diagnostics: list[Diagnostic],
    timing: Timing,
    *,
    module_name: str,
    declared_entrypoint: bool,
    module_policies: Mapping[str, str] | None,
    entry: str | None,
) -> tuple[Program, dict[str, Program]] | None:
    """Parse and check *source* and its modules for ``run``.

    Returns ``None`` when they have errors, which are then in *diagnostics*.
    """
    from .lexer import Lexer, LexerError
    from .parser import ParseError, ParseErrors, Parser
    from .target_profile import TargetProfile
    from .types import TypeError as GenoTypeError
    from .types import TypeErrors as GenoTypeErrors

    # --- Lex ---
    t_lex = time.perf_counter()
    try:
        lexer = Lexer(source, filename)
        tokens = lexer.tokenize()
    except LexerError as e:
        timing.lex_ms = (time.perf_counter() - t_lex) * 1000
        diagnostics.append(_make_diagnostic(e, ErrorCode.LEX_UNEXPECTED_CHAR))
        return None
    timing.lex_ms = (time.perf_counter() - t_lex) * 1000

    # --- Parse ---
    t_parse = time.perf_counter()
    try:
        parser = Parser(tokens, source)
        program = parser.parse_program()
    except ParseErrors as e:
        timing.parse_ms = (time.perf_counter() - t_parse) * 1000
        for err in e.errors:
            diagnostics.append(_make_diagnostic(err, ErrorCode.PARSE_UNEXPECTED_TOKEN))
        return None
    except (ParseError, RecursionError) as e:
        timing.parse_ms = (time.perf_counter() - t_parse) * 1000
        diagnostics.append(
            _make_diagnostic(e, ErrorCode.PARSE_UNEXPECTED_TOKEN)
            if isinstance(e, ParseError)
            else _make_config_diagnostic(_front_end_error_text(e, filename))
        )
        return None

    # Parse module sources (if any)
    module_sources = _with_stdlib_modules(program, cfg.modules)
    try:
        parsed_modules = _parse_modules(module_sources)
    except (ValueError, RecursionError) as e:
        timing.parse_ms = (time.perf_counter() - t_parse) * 1000
        diagnostics.append(_make_config_diagnostic(_front_end_error_text(e, filename)))
        return None
    except SYNTAX_ERRORS as e:
        timing.parse_ms = (time.perf_counter() - t_parse) * 1000
        diagnostics.extend(_project_parse_diagnostics(e))
        return None
    timing.parse_ms = (time.perf_counter() - t_parse) * 1000

    # --- Type Check ---
    t_tc = time.perf_counter()
    try:
        target_profile = TargetProfile.load(cfg.target) if cfg.target else None
        # Check the other modules' bodies too (not just the entrypoint), so
        # type errors in them are caught before execution. A module that the
        # entrypoint does not reach, such as its tests, may import it.
        _check_modules(
            {**parsed_modules, module_name: program},
            target_profile,
            cfg.example_policy,
            module_policies,
            entrypoint=module_name,
            declared_entrypoint=declared_entrypoint,
        )
        if entry is not None:
            require_entrypoint(program, entry)
    except (ValueError, RuntimeError) as e:
        timing.typecheck_ms = (time.perf_counter() - t_tc) * 1000
        diagnostics.append(_make_config_diagnostic(_front_end_error_text(e, filename)))
        return None
    except GenoTypeErrors as e:
        timing.typecheck_ms = (time.perf_counter() - t_tc) * 1000
        for type_error in e.errors:
            diagnostics.append(_make_diagnostic(type_error, ErrorCode.TYPE_MISMATCH))
        return None
    except GenoTypeError as e:
        timing.typecheck_ms = (time.perf_counter() - t_tc) * 1000
        diagnostics.append(_make_diagnostic(e, ErrorCode.TYPE_MISMATCH))
        return None
    timing.typecheck_ms = (time.perf_counter() - t_tc) * 1000
    return program, parsed_modules


def run(
    source: str,
    filename: Union[str, RunConfig] = "<api>",
    config: RunConfig | None = None,
    *,
    _module_name: str | None = None,
    _declared_entrypoint: bool = True,
    _module_policies: Mapping[str, str] | None = None,
    _dependencies: Collection[str] = (),
    _started: float | None = None,
    _entry: str | None = None,
) -> RunResult:
    """
    Parse, type-check, and execute a Geno program.

    Args:
        source: Geno source code.
        filename: Filename for error messages.
        config: Execution configuration (uses sensible defaults if None).

    Returns:
        RunResult with value, output, diagnostics, and timing.

    Notes:
        ``run(source, RunConfig(...))`` remains supported for backward
        compatibility. Prefer ``config=...`` or ``run(source, filename, config=...)``
        for new call sites.
    """
    # The front end is loaded here so that its first import is not timed.
    from . import parser, typechecker  # noqa: F401
    from .interpreter import Interpreter
    from .sandbox import (
        RecursionLimitError,
        ResourceLimitExceeded,
        SandboxConfig,
        SecurityViolation,
        StepLimitExceeded,
        TimeoutError,
    )
    from .values import RuntimeError as GenoRuntimeError

    resolved_filename = filename
    if isinstance(resolved_filename, RunConfig):
        if config is not None:
            raise TypeError(
                "run() received RunConfig both positionally and via config="
            )
        config = resolved_filename
        resolved_filename = "<api>"

    # Snapshot reusable host settings and validate their current grants together.
    # RunConfig.__post_init__ also copies the capability set for this execution.
    cfg = replace(config) if config is not None else RunConfig()
    diagnostics: list[Diagnostic] = []
    timing = Timing()
    t0 = time.perf_counter() if _started is None else _started
    deadline = None if cfg.timeout is None else t0 + cfg.timeout

    try:
        with front_end_deadline(deadline):
            front_end = _run_front_end(
                source,
                resolved_filename,
                cfg,
                diagnostics,
                timing,
                module_name=_module_name or "",
                declared_entrypoint=_declared_entrypoint,
                module_policies=_module_policies,
                entry=_entry,
            )
    except FrontEndTimeout:
        diagnostics.append(_front_end_timeout_diagnostic(cfg))
        front_end = None
    if front_end is None:
        timing.total_ms = (time.perf_counter() - t0) * 1000
        return _emit_monitoring_hook(
            cfg, RunResult(ok=False, diagnostics=diagnostics, timing=timing)
        )
    program, parsed_modules = front_end

    # --- Execute ---
    t_run = time.perf_counter()
    interp: Interpreter | None = None
    try:
        sandbox_config = SandboxConfig(
            timeout=cfg.timeout,
            max_recursion_depth=cfg.max_recursion_depth,
            max_output_length=cfg.max_output_length,
            max_steps=cfg.max_steps,
            max_collection_size=cfg.max_collection_size,
            max_integer_bits=cfg.max_integer_bits,
        )
        interp = Interpreter(
            check_examples=cfg.check_examples,
            sandbox_config=sandbox_config,
            capabilities=cfg.capabilities,
        )

        # Apply capability gating. ``None`` is fail-closed so callers that omit
        # capabilities do not accidentally expose ambient env/clock/random APIs.
        _apply_capabilities(interp, cfg.capabilities)

        # Install host callbacks (after capability gating so denied stubs take priority).
        # Require explicit capabilities when host_callbacks are provided:
        # omitting capabilities no longer silently grants all gated builtins.
        if cfg.host_callbacks:
            _install_host_callbacks(interp, cfg.host_callbacks, cfg.capabilities)

        _install_env_policy(interp, cfg)

        # The time that parsing and checking took counts. A host callback may
        # check another program, which has a deadline of its own or none.
        interp._deadline = deadline
        entry = _entry or "main"
        with front_end_deadline(None), interp.run_deadline():
            result_raw = interp.run(
                program, modules=parsed_modules, dependencies=_dependencies, entry=entry
            )
            result_value = _result_to_json(result_raw, interp)
        output = interp.get_output()
        steps = interp.steps

        timing.run_ms = (time.perf_counter() - t_run) * 1000
        timing.total_ms = (time.perf_counter() - t0) * 1000

        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=True,
                value=result_value,
                value_raw=result_raw,
                output=output,
                diagnostics=diagnostics,
                timing=timing,
                steps_used=steps,
                # Classified from the same resolved program that just ran, so a
                # process boundary above this call does not resolve it again.
                entrypoint_kind=classify_entrypoint_result(
                    program, parsed_modules, entry
                ),
            ),
        )

    # Exception ordering matters: subclasses must be caught before their
    # parent classes.  StepLimitExceeded and RecursionLimitError are both
    # subclasses of ResourceLimitExceeded, so they must precede it.
    # GenoRuntimeError is the broadest runtime exception and goes last.

    except StepLimitExceeded as e:
        _finalize_timing(timing, "run_ms", t_run, t0)
        diagnostics.append(_limit_diagnostic(e, ErrorCode.SANDBOX_STEP_LIMIT, str(e)))
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                output=_partial_output(interp),
                diagnostics=diagnostics,
                timing=timing,
                steps_used=interp.steps if interp is not None else 0,
            ),
        )

    except RecursionLimitError as e:
        _finalize_timing(timing, "run_ms", t_run, t0)
        diagnostics.append(
            _limit_diagnostic(e, ErrorCode.SANDBOX_RECURSION_LIMIT, str(e))
        )
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                output=_partial_output(interp),
                diagnostics=diagnostics,
                timing=timing,
                steps_used=interp.steps if interp is not None else 0,
            ),
        )

    except RecursionError as e:
        # Host-language recursion limit can still be reached even with the
        # interpreter's own depth check (e.g. effects and match chains use
        # extra Python frames). Convert to a Geno-level E502 rather than
        # letting the host RecursionError leak past the sandbox (issue #650).
        _finalize_timing(timing, "run_ms", t_run, t0)
        diagnostics.append(
            Diagnostic(
                code=ErrorCode.SANDBOX_RECURSION_LIMIT,
                message=f"Host recursion limit exceeded: {e}",
                severity=Severity.ERROR,
            )
        )
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                output=_partial_output(interp),
                diagnostics=diagnostics,
                timing=timing,
                steps_used=interp.steps if interp is not None else 0,
            ),
        )

    except (TimeoutError, ResourceLimitExceeded) as e:
        _finalize_timing(timing, "run_ms", t_run, t0)
        code = (
            ErrorCode.SANDBOX_TIMEOUT
            if isinstance(e, TimeoutError)
            else ErrorCode.SANDBOX_RESOURCE_LIMIT
        )
        diagnostics.append(_limit_diagnostic(e, code, str(e)))
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                output=_partial_output(interp),
                diagnostics=diagnostics,
                timing=timing,
                steps_used=interp.steps if interp is not None else 0,
            ),
        )

    except SecurityViolation as e:
        _finalize_timing(timing, "run_ms", t_run, t0)
        diagnostics.append(
            _limit_diagnostic(e, ErrorCode.SANDBOX_SECURITY_VIOLATION, str(e))
        )
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                output=_partial_output(interp),
                diagnostics=diagnostics,
                timing=timing,
                steps_used=interp.steps if interp is not None else 0,
            ),
        )

    except GenoRuntimeError as e:
        _finalize_timing(timing, "run_ms", t_run, t0)
        diagnostics.append(_runtime_diagnostic(e, ErrorCode.RUNTIME_UNKNOWN))
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                output=_partial_output(interp),
                diagnostics=diagnostics,
                timing=timing,
                steps_used=interp.steps if interp is not None else 0,
            ),
        )


# How often a result may repeat parts it holds in several places: a few hundred
# megabytes of JSON values.
_MAX_REPEATED_RESULT_PARTS = 1_000_000


class _ConvertedParts(set[int]):
    """The ids of the containers that the conversion of one result is inside.

    ``value_to_json`` adds each container it enters. A part that the value
    holds in many places is written out in each of them, so the repeats are
    limited and the run's deadline is checked on the way.
    """

    def __init__(self, interp: Interpreter) -> None:
        super().__init__()
        self._interp = interp
        self._known: set[int] = set()
        self._repeats = 0

    def add(self, part: int) -> None:
        super().add(part)
        if part not in self._known:
            self._known.add(part)
        else:
            self._repeats += 1
            if self._repeats > _MAX_REPEATED_RESULT_PARTS:
                raise RuntimeLimitError(
                    "The returned value is too large to convert: it repeats the "
                    "same parts more than "
                    f"{_MAX_REPEATED_RESULT_PARTS} times",
                    limit="output",
                )
        if (len(self._known) + self._repeats) % 256 == 0:
            self._interp._check_timeout()


def _result_to_json(value: Any, interp: Interpreter) -> Any:
    """``value_to_json(value)`` within the limits of the run that returned it."""
    try:
        return value_to_json(value, _ConvertedParts(interp))
    except MemoryError:
        raise interp._memory_limit_error() from None


def _partial_output(interp: Interpreter | None) -> str:
    """Output a failed run printed before it stopped (#130)."""
    return interp.get_output() if interp is not None else ""


def run_path(
    path: str,
    config: RunConfig | None = None,
    *,
    _source: str | None = None,
    _entry: str | None = None,
) -> RunResult:
    """
    Resolve a Geno file or project from disk, then execute its entrypoint.

    Explicit ``RunConfig.modules`` overlays take precedence over filesystem
    project modules, but the resolved entrypoint source always comes from *path*,
    or is ``_source``, which stands in for the text of that file. ``_entry``
    names the function to run instead of ``main``.
    """
    cfg = config or RunConfig()
    t0 = time.perf_counter()
    try:
        with front_end_deadline(None if cfg.timeout is None else t0 + cfg.timeout):
            return _run_path(path, cfg, t0, _source, _entry)
    except FrontEndTimeout:
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                diagnostics=[_front_end_timeout_diagnostic(cfg)],
                timing=Timing(total_ms=(time.perf_counter() - t0) * 1000),
            ),
        )


def _run_path(
    path: str,
    cfg: RunConfig,
    t0: float,
    _source: str | None,
    _entry: str | None,
) -> RunResult:
    timing = Timing()
    in_memory: dict[str | Path, str] = {}

    try:
        in_memory = _in_memory_modules(path, cfg.modules)
        resolved = resolve_project_context(
            path, source_override=_source, source_overrides=in_memory
        )
        merged_inputs = resolved.merged_module_inputs(cfg.modules)
        effective_modules = merged_inputs.module_sources
        overlay_names = merged_inputs.overlay_graph_keys or None
        from .target_profile import resolve_manifest_targets

        target_names = (
            [cfg.target]
            if cfg.target is not None
            else resolve_manifest_targets(resolved.project.root)
        )
        module_paths = {
            name: str(resolved_file.path)
            for name, resolved_file in resolved.dependency_graph.file_map.items()
        }
        module_paths.update(merged_inputs.module_paths)
    except SYNTAX_ERRORS as exc:
        timing.total_ms = (time.perf_counter() - t0) * 1000
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                diagnostics=_project_parse_diagnostics(exc, in_memory),
                timing=timing,
            ),
        )
    except (
        OSError,
        DependencyGraphError,
        ProjectGraphError,
        ProjectResolutionError,
        ValueError,
        RecursionError,
    ) as exc:
        timing.total_ms = (time.perf_counter() - t0) * 1000
        message = (
            _front_end_error_text(exc, path)
            if isinstance(exc, (ValueError, RecursionError))
            else describe_project_resolution_error(exc)
        )
        return _emit_monitoring_hook(
            cfg,
            RunResult(
                ok=False,
                diagnostics=[
                    Diagnostic(
                        code=ErrorCode.PROJECT_RESOLUTION_ERROR,
                        message=message,
                        severity=Severity.ERROR,
                    )
                ],
                timing=timing,
            ),
        )

    if resolved.start_notice is not None:
        warnings.warn(resolved.start_notice, DeprecationWarning, stacklevel=3)
    example_policy = (
        cfg.example_policy
        if cfg.example_policy is not None
        else resolved.project.example_policy
    )
    if len(target_names) > 1:
        diagnostics: list[Diagnostic] = []
        for target_name in target_names:
            check_result = check(
                resolved.source,
                _module_name=resolved.entrypoint,
                _declared_entrypoint=resolved.project.entrypoint is not None,
                _module_policies=resolved.dependency_example_policies,
                filename=resolved.filename,
                modules=effective_modules,
                target=target_name,
                example_policy=example_policy,
            )
            if not check_result.ok:
                diagnostics.extend(
                    _prefix_diagnostics_for_target(
                        check_result.diagnostics,
                        target_name,
                        enabled=True,
                    )
                )
        if diagnostics:
            timing.total_ms = (time.perf_counter() - t0) * 1000
            diagnostics = _remap_module_diagnostic_locations(
                diagnostics,
                module_paths,
                overlay_names,
            )
            return _emit_monitoring_hook(
                cfg,
                RunResult(ok=False, diagnostics=diagnostics, timing=timing),
            )

    effective_target = target_names[0] if target_names else None
    result = run(
        resolved.source,
        _module_name=resolved.entrypoint,
        _declared_entrypoint=resolved.project.entrypoint is not None,
        _module_policies=resolved.dependency_example_policies,
        _dependencies=merged_inputs.dependencies,
        _started=t0,
        _entry=_entry,
        filename=resolved.filename,
        config=replace(
            cfg,
            modules=effective_modules,
            target=effective_target,
            example_policy=example_policy,
        ),
    )
    result.diagnostics = _remap_module_diagnostic_locations(
        result.diagnostics,
        module_paths,
        overlay_names,
    )
    return result


def check(
    source: str,
    filename: str = "<api>",
    modules: dict[str, str] | None = None,
    target: str | None = None,
    *,
    example_policy: str = "all",
    _module_name: str | None = None,
    _declared_entrypoint: bool = True,
    _module_policies: Mapping[str, str] | None = None,
    _check_default_run: bool = False,
    _lint_modules: Collection[str] | None = None,
    _parsed_program: Program | None = None,
    _parsed_modules: Mapping[str, Program] | None = None,
) -> CheckResult:
    """
    Parse and type-check Geno source code without executing it.

    Args:
        source: Geno source code.
        filename: Filename for error messages.
        modules: Optional map of module names to Geno source strings.
        target: Optional target for builtin and backend-lowering validation.
            A real filename also supplies the entrypoint module name for
            project-style target validation.

    Returns:
        CheckResult with ok status and diagnostics. A program that passes
        can still carry warnings (``Severity.WARNING``), such as W300.
    """
    from .lexer import Lexer, LexerError
    from .parser import ParseError, ParseErrors, Parser
    from .target_profile import TargetProfile
    from .target_validation import (
        TargetValidationError,
        validate_default_run_lowering_for_program,
        validate_program_collection_for_target,
    )
    from .types import TypeError, TypeErrors

    diagnostics: list[Diagnostic] = []
    timing = Timing()
    t0 = time.perf_counter()

    if _parsed_program is not None:
        program = _parsed_program
        t_parse = time.perf_counter()
    else:
        # --- Lex ---
        t_lex = time.perf_counter()
        try:
            lexer = Lexer(source, filename)
            tokens = lexer.tokenize()
        except LexerError as e:
            _finalize_timing(timing, "lex_ms", t_lex, t0)
            diagnostics.extend(_source_parse_diagnostics(e, modules))
            return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
        timing.lex_ms = (time.perf_counter() - t_lex) * 1000

        # --- Parse ---
        t_parse = time.perf_counter()
        try:
            parser = Parser(tokens, source)
            program = parser.parse_program()
        except (ParseErrors, ParseError) as e:
            _finalize_timing(timing, "parse_ms", t_parse, t0)
            diagnostics.extend(_source_parse_diagnostics(e, modules))
            return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
        except RecursionError as e:
            _finalize_timing(timing, "parse_ms", t_parse, t0)
            diagnostics.append(
                _make_config_diagnostic(_front_end_error_text(e, filename))
            )
            return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)

    # Parse module sources (if any)
    module_sources = _with_stdlib_modules(program, modules)
    try:
        if _parsed_modules:
            parsed_modules = {}
            missing_sources: dict[str, str] = {}
            for name, mod_source in module_sources.items():
                cached = _parsed_modules.get(name)
                if cached is not None:
                    parsed_modules[name] = cached
                else:
                    missing_sources[name] = mod_source
            if missing_sources:
                parsed_modules.update(_parse_modules(missing_sources))
        else:
            parsed_modules = _parse_modules(module_sources)
    except (ValueError, RecursionError) as e:
        _finalize_timing(timing, "parse_ms", t_parse, t0)
        diagnostics.append(_make_config_diagnostic(_front_end_error_text(e, filename)))
        return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
    except SYNTAX_ERRORS as e:
        _finalize_timing(timing, "parse_ms", t_parse, t0)
        diagnostics.extend(_project_parse_diagnostics(e))
        return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
    timing.parse_ms = (time.perf_counter() - t_parse) * 1000

    # --- Type Check ---
    t_tc = time.perf_counter()
    try:
        target_profile = TargetProfile.load(target) if target else None
        # Check the other modules' bodies too (not just the entrypoint)
        _check_modules(
            {**parsed_modules, _module_name or "": program},
            target_profile,
            example_policy,
            _module_policies,
            entrypoint=_module_name or "",
            declared_entrypoint=_declared_entrypoint,
        )
        entrypoint_name = _module_name
        if entrypoint_name is None and filename and not filename.startswith("<"):
            entrypoint_name = Path(filename).stem or None
        if target_profile is not None:
            validate_program_collection_for_target(
                program,
                parsed_modules,
                target_profile,
                entrypoint_name=entrypoint_name,
            )
        elif _check_default_run:
            validate_default_run_lowering_for_program(
                program, parsed_modules, entrypoint_name=entrypoint_name
            )
    except TargetValidationError as e:
        _finalize_timing(timing, "typecheck_ms", t_tc, t0)
        diagnostics.append(_make_diagnostic(e, ErrorCode.TYPE_MISMATCH))
        return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
    except (ValueError, RuntimeError) as e:
        _finalize_timing(timing, "typecheck_ms", t_tc, t0)
        diagnostics.append(_make_config_diagnostic(_front_end_error_text(e, filename)))
        return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
    except TypeErrors as e:
        _finalize_timing(timing, "typecheck_ms", t_tc, t0)
        for type_error in e.errors:
            diagnostics.append(_make_diagnostic(type_error, ErrorCode.TYPE_MISMATCH))
        return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
    except TypeError as e:
        _finalize_timing(timing, "typecheck_ms", t_tc, t0)
        diagnostics.append(_make_diagnostic(e, ErrorCode.TYPE_MISMATCH))
        return CheckResult(ok=False, diagnostics=diagnostics, timing=timing)
    timing.typecheck_ms = (time.perf_counter() - t_tc) * 1000

    diagnostics.extend(
        _redeclared_var_warnings(
            program,
            parsed_modules,
            _lint_modules,
            source=source,
            module_sources=module_sources,
        )
    )
    timing.total_ms = (time.perf_counter() - t0) * 1000
    return CheckResult(ok=True, diagnostics=diagnostics, timing=timing)


def _redeclared_var_warnings(
    program: Program,
    parsed_modules: Mapping[str, Program] | None,
    lint_modules: Collection[str] | None,
    *,
    source: str | None = None,
    module_sources: Mapping[str, str] | None = None,
) -> list[Diagnostic]:
    """The W3xx warnings for the entrypoint and the caller's own modules.

    ``lint_modules`` names the modules to report on. When it is None, every
    supplied module is reported except an unmodified shipped standard-library
    module, which ``_module_filename`` gives its real path.
    """
    from .source_lints import source_lint_warnings
    from .var_shadowing import find_redeclared_vars, is_std_module_path

    found = find_redeclared_vars(program)
    found.extend(source_lint_warnings(program, source))
    for name, module in (parsed_modules or {}).items():
        if lint_modules is not None:
            if name not in lint_modules:
                continue
        elif is_std_module_path(module.location.filename):
            continue
        found.extend(find_redeclared_vars(module))
        found.extend(source_lint_warnings(module, (module_sources or {}).get(name)))
    return found


def fix(
    source: str,
    filename: str = "<api>",
    modules: dict[str, str] | None = None,
    target: str | None = None,
    *,
    max_rounds: int | None = None,
    _check: Callable[[str], CheckResult] | None = None,
) -> FixResult:
    """
    Apply the fixes that ``check`` reports until none is left.

    Each round applies the first fix of every error in ``source``, skipping
    one that overlaps a fix already taken, and checks again: a fixed parse
    error can reveal a type error with a fix of its own. Errors in
    ``modules`` are reported in the result but not fixed: their edits are
    positions in another text. Stops when a round changes nothing, or after
    ``max_rounds`` rounds if given. ``_check`` replaces ``check`` for a source
    that belongs to a project on disk.
    """
    from .diagnostics import applicable_fix, apply_fixes, fix_round_limit

    def check_source(text: str) -> CheckResult:
        if _check is not None:
            return _check(text)
        return check(text, filename, modules, target)

    applied = 0
    seen = {hash(source)}
    result = check_source(source)
    for _round in range(fix_round_limit(source) if max_rounds is None else max_rounds):
        fixes = [
            fix
            for diagnostic in result.diagnostics
            if diagnostic.severity is Severity.ERROR
            and diagnostic.location is not None
            and diagnostic.location.filename == filename
            and (fix := applicable_fix(diagnostic.fixes)) is not None
        ]
        fixed, count = apply_fixes(source, fixes)
        if count == 0 or hash(fixed) in seen:
            break
        seen.add(hash(fixed))
        source, applied = fixed, applied + count
        result = check_source(source)
    return FixResult(source=source, applied=applied, check=result)


def check_path(
    path: str,
    modules: dict[str, str] | None = None,
    target: str | None = None,
    *,
    _source: str | None = None,
) -> CheckResult:
    """Resolve, type-check, and target-validate a Geno file or project.

    ``_source`` stands in for the text of the file at *path*.
    """
    timing = Timing()
    t0 = time.perf_counter()
    in_memory: dict[str | Path, str] = {}

    try:
        in_memory = _in_memory_modules(path, modules)
        resolved = resolve_project_context(
            path,
            source_override=_source,
            source_overrides=in_memory,
            allow_missing_imports=True,
        )
        merged_inputs = resolved.merged_module_inputs(modules)
        effective_modules = merged_inputs.module_sources
        overlay_names = merged_inputs.overlay_graph_keys or None
        from .target_profile import resolve_manifest_targets

        manifest_targets = resolve_manifest_targets(resolved.project.root)
        target_names: list[str] = [target] if target is not None else manifest_targets
        module_paths = {
            name: str(resolved_file.path)
            for name, resolved_file in resolved.dependency_graph.file_map.items()
        }
        module_paths.update(merged_inputs.module_paths)
        # Warnings cover the project's own modules, not the standard
        # library or installed dependencies.
        from .var_shadowing import is_std_module_path

        file_map = resolved.dependency_graph.file_map
        lint_modules = {
            name
            for name in effective_modules or {}
            if not (name in file_map and file_map[name].is_dependency)
            and not is_std_module_path(module_paths.get(name, ""))
        }
    except SYNTAX_ERRORS as exc:
        timing.total_ms = (time.perf_counter() - t0) * 1000
        return CheckResult(
            ok=False,
            diagnostics=_project_parse_diagnostics(exc, in_memory),
            timing=timing,
        )
    except (
        OSError,
        DependencyGraphError,
        ProjectGraphError,
        ProjectResolutionError,
        ValueError,
        RecursionError,
    ) as exc:
        timing.total_ms = (time.perf_counter() - t0) * 1000
        message = (
            _front_end_error_text(exc, path)
            if isinstance(exc, (ValueError, RecursionError))
            else describe_project_resolution_error(exc)
        )
        return CheckResult(
            ok=False,
            diagnostics=[
                Diagnostic(
                    code=ErrorCode.PROJECT_RESOLUTION_ERROR,
                    message=message,
                    severity=Severity.ERROR,
                )
            ],
            timing=timing,
        )

    diagnostics: list[Diagnostic] = []
    result = CheckResult(ok=True, timing=timing)
    check_targets: list[str | None] = list(target_names) if target_names else [None]
    reuse_parsed = modules is None and len(check_targets) == 1
    parsed_program = (
        resolved.dependency_graph.parsed.get(resolved.entrypoint)
        if reuse_parsed
        else None
    )
    parsed_modules = resolved.parsed_modules if reuse_parsed else None
    for target_name in check_targets:
        current = check(
            resolved.source,
            filename=resolved.filename,
            modules=effective_modules,
            target=target_name,
            example_policy=resolved.project.example_policy,
            _module_name=resolved.entrypoint,
            _declared_entrypoint=resolved.project.entrypoint is not None,
            _module_policies=resolved.dependency_example_policies,
            _lint_modules=lint_modules,
            _parsed_program=parsed_program,
            _parsed_modules=parsed_modules,
        )
        if not current.ok:
            diagnostics.extend(
                _prefix_diagnostics_for_target(
                    current.diagnostics,
                    cast(str, target_name),
                    enabled=target_name is not None and len(target_names) > 1,
                )
            )
        result = current

    if diagnostics:
        result = CheckResult(ok=False, diagnostics=diagnostics, timing=result.timing)
    result.diagnostics = _remap_module_diagnostic_locations(
        result.diagnostics,
        module_paths,
        overlay_names,
        from_file=resolved.dependency_graph.from_file,
    )
    return result


def constrain_prefix(prefix: str) -> ConstraintResult:
    """
    Compute next-token constraints for a partial Geno source prefix.

    Args:
        prefix: Partial Geno source code.

    Returns:
        ConstraintResult with the allowed-next-token set and validation status.
    """
    from .constraints import allowed_next_for_prefix
    from .constraints import validate_prefix as constraints_validate_prefix

    allowed_next = allowed_next_for_prefix(prefix)
    valid, error = constraints_validate_prefix(prefix)
    return ConstraintResult(
        allowed_next=allowed_next,
        valid=valid,
        error=error,
        unclosed_blocks=tuple(allowed_next.expected_end_stack),
    )


def validate_prefix(prefix: str) -> tuple[bool, str | None]:
    """
    Check whether a partial Geno source prefix can still be extended validly.

    Args:
        prefix: Partial Geno source code.

    Returns:
        ``(is_valid, error_message)``.
    """
    from .constraints import validate_prefix as constraints_validate_prefix

    return cast(tuple[bool, str | None], constraints_validate_prefix(prefix))


# =============================================================================
# Capability Gating
# =============================================================================


def _apply_capabilities(interp, capabilities: set[str] | None) -> None:
    """Replace disallowed builtins with stubs that raise capability-denied errors."""
    interp.apply_capabilities(capabilities)


# Builtins that return Result since Geno 0.6 (proposal 0009). A host callback
# for one keeps the 0.5 contract: it returns the success value and raises on
# failure, and the interpreter sees Ok(value) or Err(message).
_RESULT_HOST_CALLBACKS = frozenset(
    {"fs_read_text", "fs_write_text", "http_fetch", "http_post"}
)

# Builtins that take a function, which their host callback calls.
_FUNCTION_HOST_CALLBACKS = frozenset(
    {"fs_each_line", "fs_each_chunk", "stdin_each_line", "http_route"}
)


def _plain_host_value(value: Any) -> Any:
    """*value* without subclasses of str, int, float, list and tuple.

    Values are equal, and patterns match, by the exact type. A member of a
    StrEnum or IntEnum gives its value.
    """
    from .values import ConstructorValue

    kind = type(value)
    if kind in (str, int, float, bool, bytes):
        return value
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, int):
        return int.__int__(value)
    if isinstance(value, float):
        return float.__float__(value)
    if isinstance(value, (list, tuple)):
        plain = [_plain_host_value(item) for item in value]
        if kind in (list, tuple) and all(map(operator.is_, plain, value)):
            return value
        return plain if isinstance(value, list) else tuple(plain)
    if isinstance(value, ConstructorValue):
        fields = {k: _plain_host_value(v) for k, v in value.fields.items()}
        if any(fields[k] is not v for k, v in value.fields.items()):
            return ConstructorValue(value.constructor, fields, value.scope)
    return value


def _result_host_callback(callback: Callable) -> Callable:
    from .values import ConstructorValue

    def call(*args: Any) -> Any:
        try:
            value = _plain_host_value(callback(*args))
        except (OSError, ValueError, RuntimeError) as exc:
            return ConstructorValue("Err", {"error": str(exc)})
        if isinstance(value, ConstructorValue) and value.constructor in {"Ok", "Err"}:
            return value
        return ConstructorValue("Ok", {"value": value})

    return call


class _HostFunction:
    """A Geno function as a host callback gets it: the host can call it.

    ``value`` is the interpreter's function value; its attributes show through.
    """

    def __init__(self, interp: Interpreter, value: Any, *, route: bool) -> None:
        self.value = value
        self._interp = interp
        self._route = route

    def __call__(self, *args: Any) -> Any:
        interp, value = self._interp, self.value
        plain = [_plain_host_value(arg) for arg in args]
        if not self._route:
            return interp._call_function(value, plain)
        # A route handler outlives the call that installs it, and can outlive
        # the run: each request has its own budget and stack, as under
        # `geno run --unsafe`.
        from ._serve import _run_serve_handler

        return interp.run_with_recursion_room(
            lambda: _run_serve_handler(interp, value, *plain)
        )

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):  # copy looks these up before `value` is set
            raise AttributeError(name)
        return getattr(self.value, name)

    def __repr__(self) -> str:
        return repr(self.value)


def _made_by(value: Any, *constructors: str) -> bool:
    from .values import ConstructorValue

    return isinstance(value, ConstructorValue) and value.constructor in constructors


# What a callback returns, by the type its builtin returns. A Bool or Unit
# builtin takes any value, and the four of _RESULT_HOST_CALLBACKS are wrapped.
_HOST_RESULT_KINDS: tuple[tuple[type, str, Callable[[Any], bool]], ...] = (
    (
        OptionType,
        "ConstructorValue Some or None",
        lambda value: _made_by(value, "Some", "None"),
    ),
    (
        ResultType,
        "ConstructorValue Ok or Err",
        lambda value: _made_by(value, "Ok", "Err"),
    ),
    (StringType, "a str", lambda value: isinstance(value, str)),
    (ListType, "a list", lambda value: isinstance(value, list)),
    (IntType, "a number", lambda value: isinstance(value, Number)),
    (FloatType, "a number", lambda value: isinstance(value, Number)),
)


def _checked_host_callback(name: str, callback: Callable) -> Callable:
    from .builtin_registry import source_builtin_specs
    from .values import ConstructorValue
    from .values import RuntimeError as GenoRuntimeError

    signature = source_builtin_specs()[name].signature
    result = None if signature is None else signature.return_type
    checks = [kind[1:] for kind in _HOST_RESULT_KINDS if isinstance(result, kind[0])]
    if not checks:
        return lambda *args: _plain_host_value(callback(*args))
    [(expected, accepts)] = checks

    def call(*args: Any) -> Any:
        value = callback(*args)
        if isinstance(value, tuple) and isinstance(result, ListType):
            value = list(value)
        if accepts(value):
            return _plain_host_value(value)
        kind = f"a Python {type(value).__name__}"
        if isinstance(value, ConstructorValue):
            kind = f"ConstructorValue {value.constructor}"
        raise GenoRuntimeError(
            f"The host callback for '{name}' must return {expected}, not {kind}"
        )

    return call


def _function_host_callback(
    interp: Interpreter, name: str, callback: Callable
) -> Callable:
    from .builtins import _FUNCTION_VALUES

    def call(*args: Any) -> Any:
        return callback(
            *(
                _HostFunction(interp, arg, route=name == "http_route")
                if isinstance(arg, _FUNCTION_VALUES)
                else arg
                for arg in args
            )
        )

    return call


def _install_host_callbacks(
    interp, host_callbacks: dict[str, Callable], capabilities: set[str] | None
) -> None:
    """Replace host-callback stubs with host-provided callables.

    Only installs callbacks for builtins that are capability-allowed.
    If a capability is granted but no callback is provided, the stub
    stays in place (raises RUNTIME_HOST_CALLBACK_MISSING at call time).
    """
    from .values import BuiltinFunction

    env = interp.global_env
    allowed_gated = _allowed_gated_builtins(capabilities)
    # Unknown/typo'd keys were already rejected in RunConfig.__post_init__; this
    # path only decides installation vs the ungranted-capability warning.
    for name, callback in host_callbacks.items():
        if name not in allowed_gated:
            # Valid builtin, but its capability was not granted, so the stub
            # stays capability-denied and the callback would never run. Warn
            # rather than drop silently.
            logger.warning(
                "host_callbacks entry %r will not take effect: its capability "
                "is not granted in this RunConfig, so the builtin stays "
                "capability-denied.",
                name,
            )
            continue
        # Only install if the builtin exists in the environment
        current = env.bindings.get(name)
        if isinstance(current, BuiltinFunction):
            if name in _RESULT_HOST_CALLBACKS:
                callback = _result_host_callback(callback)
            else:
                callback = _checked_host_callback(name, callback)
            if name in _FUNCTION_HOST_CALLBACKS:
                callback = _function_host_callback(interp, name, callback)
            env.bindings[name] = BuiltinFunction(
                name=current.name,
                func=callback,
                arity=current.arity,
                param_names=current.param_names,
            )
        else:  # pragma: no cover - defensive: granted gated builtin always a stub
            logger.warning(
                "host_callbacks entry %r has no installable builtin stub; skipped.",
                name,
            )


def _install_env_policy(interp, cfg: RunConfig) -> None:
    """Wrap env builtins with the configured variable allowlist policy."""
    if not _env_policy_configured(cfg):
        return
    allowed_gated = _allowed_gated_builtins(cfg.capabilities)
    if not {"env_get", "env_get_or", "cli_args"} & allowed_gated:
        return

    from .values import BuiltinFunction
    from .values import RuntimeError as GenoRuntimeError

    env = interp.global_env

    def _deny(builtin_name: str, env_name: str) -> None:
        raise GenoRuntimeError(
            f"{builtin_name}: environment variable {env_name!r} is not allowed "
            "by the host env policy",
            error_code=ErrorCode.RUNTIME_CAPABILITY_DENIED,
        )

    def _check_name(builtin_name: str, env_name: str) -> None:
        if not _env_name_allowed_by_policy(env_name, cfg):
            _deny(builtin_name, env_name)

    current_env_get = env.bindings.get("env_get")
    if "env_get" in allowed_gated and isinstance(current_env_get, BuiltinFunction):
        original_env_get = current_env_get.func

        def policy_env_get(name: str):
            if isinstance(name, str):
                _check_name("env_get", name)
            return original_env_get(name)

        env.bindings["env_get"] = BuiltinFunction(
            current_env_get.name,
            policy_env_get,
            current_env_get.arity,
            current_env_get.param_names,
        )

    current_env_get_or = env.bindings.get("env_get_or")
    if "env_get_or" in allowed_gated and isinstance(
        current_env_get_or,
        BuiltinFunction,
    ):
        original_env_get_or = current_env_get_or.func

        def policy_env_get_or(name: str, default: str):
            if isinstance(name, str):
                _check_name("env_get_or", name)
            return original_env_get_or(name, default)

        env.bindings["env_get_or"] = BuiltinFunction(
            current_env_get_or.name,
            policy_env_get_or,
            current_env_get_or.arity,
            current_env_get_or.param_names,
        )

    current_cli_args = env.bindings.get("cli_args")
    if "cli_args" in allowed_gated and isinstance(current_cli_args, BuiltinFunction):
        original_cli_args = current_cli_args.func

        def policy_cli_args():
            _check_name("cli_args", "GENO_CLI_ARGS")
            return original_cli_args()

        env.bindings["cli_args"] = BuiltinFunction(
            current_cli_args.name,
            policy_cli_args,
            current_cli_args.arity,
            current_cli_args.param_names,
        )
