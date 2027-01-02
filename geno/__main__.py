"""
Geno Command-Line Interface
===========================

Usage:
    geno                    # Start REPL
    geno run <file>         # Run a Geno file
    geno compile <file>     # Compile to Python
    geno check <file>       # Type check only
    geno constrain [prefix] # Inspect next-token constraints for a prefix
    geno install            # Install dependencies from geno.toml
    geno add <name> [url]   # Add a git dependency or curated package
    geno remove <name>      # Remove a dependency
    geno update [name]      # Update dependencies
    geno lsp                # Start LSP server
    geno mcp                # Start MCP server over stdio
    geno serve              # Run the hosted HTTP runtime
"""

import argparse
import math
import os
import sys
from collections.abc import Sequence
from typing import Any, NoReturn, cast

from .capabilities import (
    ALLOW_ENV_HELP,
    CapabilityParseError,
    isolated_cap_help,
    isolated_env_name_error,
    isolated_run_cap_help,
    normalize_capability_values,
)
from .cli._util import (
    _check_python_version,
    end_without_stdout,
    is_lost_output,
)
from .cli._util import (
    _emit_unsupported_python_error as _emit_unsupported_python_error,
)
from .cli._util import (
    _format_source_snippet as _format_source_snippet,
)
from .cli._util import (
    _print_error as _print_error,
)
from .cli._util import (
    _print_runtime_error as _print_runtime_error,
)
from .execution_limits import (
    DEFAULT_INTERPRETER_MAX_STEPS,
    DEFAULT_MAX_RECURSION_DEPTH,
    DEFAULT_PROCESS_MAX_MEMORY_BYTES,
    DEFAULT_PROPERTY_SEED,
    DEFAULT_PROPERTY_TRIALS,
    DEFAULT_TEST_MAX_STEPS,
    DEFAULT_TEST_TIMEOUT,
    MAX_PROPERTY_TRIALS,
)
from .exit_status import end_by_interrupt
from .stdin_source import STDIN_ARGUMENT

# Subcommand implementations are imported lazily: eagerly importing every
# subcommand made each CLI invocation pay for all of them. dispatch_args
# imports the selected command at its call site, and the module-level
# __getattr__ below preserves ``from geno.__main__ import run_file``-style
# re-exports for existing callers (tests, scripts).
_LAZY_REEXPORTS = {
    "format_files": "geno._cli_format",
    "migrate_files": "geno.cli.migrate",
    "build_app": "geno.cli.build",
    "bundle_project": "geno.cli.build",
    "check_file": "geno.cli.check",
    "check_paths": "geno.cli.check",
    "fix_file": "geno.cli.check",
    "compile_file": "geno.cli.compile",
    "constrain_cli": "geno.cli.constrain",
    "_resolve_doc_modules": "geno.cli.docs",
    "generate_docs": "geno.cli.docs",
    "init_project": "geno.cli.init",
    "start_lsp": "geno.cli.lsp",
    "start_mcp": "geno.cli.mcp",
    "pkg_add": "geno.cli.pkg",
    "pkg_install": "geno.cli.pkg",
    "pkg_remove": "geno.cli.pkg",
    "pkg_search": "geno.cli.pkg",
    "pkg_update": "geno.cli.pkg",
    "start_repl": "geno.cli.repl",
    "run_file": "geno.cli.run",
    "_build_dev_server_html": "geno.cli.serve",
    "dev_server": "geno.cli.serve",
    "serve_runtime": "geno.cli.serve",
    "_print_test_results": "geno.cli.test",
    "_run_test_suite_once": "geno.cli.test",
    "_run_tests_watch": "geno.cli.test",
    "run_tests": "geno.cli.test",
    "_resolve_watch_files": "geno.cli.watch",
    "_snapshot_watch_mtimes": "geno.cli.watch",
    "watch_run": "geno.cli.watch",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_REEXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    return getattr(importlib.import_module(module_name), name)


def _command(name: str) -> Any:
    """Resolve a subcommand implementation for dispatch.

    Module globals win so tests and scripts that monkeypatch
    ``geno.__main__.<name>`` still intercept dispatch; otherwise the
    implementation is imported lazily via __getattr__.
    """
    override = globals().get(name)
    if override is not None:
        return override
    return __getattr__(name)


def _positive_int_arg(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _non_negative_int_arg(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return parsed


def _port_arg(value: str) -> int:
    message = "must be a port number from 0 to 65535"
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if not 0 <= parsed <= 65535:
        raise argparse.ArgumentTypeError(message)
    return parsed


def _allow_env_name_arg(value: str) -> str:
    problem = isolated_env_name_error(value)
    if problem is not None:
        raise argparse.ArgumentTypeError(problem)
    return value


def _property_trials_arg(value: str) -> int:
    message = f"must be an integer from 1 to {MAX_PROPERTY_TRIALS}"
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if not 1 <= parsed <= MAX_PROPERTY_TRIALS:
        raise argparse.ArgumentTypeError(message)
    return parsed


def _positive_float_arg(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return parsed


def _add_grant_options(
    parser: argparse.ArgumentParser, cap_help: str, allow_env_help: str
) -> None:
    parser.add_argument(
        "--cap",
        action="append",
        dest="capabilities",
        metavar="CAPABILITY",
        help=cap_help,
    )
    parser.add_argument(
        "--allow-env",
        action="append",
        dest="allow_env",
        metavar="NAME",
        type=_allow_env_name_arg,
        help=allow_env_help,
    )


def _granted_capabilities(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> set[str] | None:
    """The ``--cap`` grant, which may be comma-separated, or None without one."""
    if not args.capabilities:
        return None
    try:
        return normalize_capability_values(args.capabilities, allow_comma=True)
    except CapabilityParseError as exc:
        parser.error(str(exc))


class _PlacedArgument(str):
    """A command-line argument that knows its place on the command line."""

    position: int

    @classmethod
    def place(cls, argv: list[str]) -> list[str]:
        placed: list[str] = []
        for position, text in enumerate(argv):
            argument = cls(text)
            argument.position = position
            placed.append(argument)
        return placed


class _ArgumentParser(argparse.ArgumentParser):
    """A parser whose ``--help`` and ``--version`` can fail as commands do.

    An option has to be written in full: an abbreviation would turn a typo such
    as ``--unsaf`` into another option."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)
        self.commands: dict[str, _ArgumentParser] = {}

    def nearest_option(self, argument: str) -> str | None:
        """The option *argument* most likely means, if it looks like one of them."""
        from difflib import get_close_matches  # only for an unknown option

        name = argument.partition("=")[0].lstrip("-").replace("_", "-").lower()
        if not argument.startswith("-") or len(name) < 3:
            return None
        options = [o for o in self._option_string_actions if o.startswith("--")]
        prefixed = [o for o in options if o.startswith(f"--{name}")]
        near = prefixed or get_close_matches(f"--{name}", options, n=1, cutoff=0.8)
        return near[0] if near else None

    def _print_message(self, message: str, file: Any = None) -> None:
        # argparse ignores an error in writing it, as on unbuffered stdout.
        if file is not None and file is sys.stdout:
            file.write(message)
        else:
            super()._print_message(message, file)


def build_parser() -> _ArgumentParser:
    """Build the Geno command-line parser without executing a command."""
    from . import __version__

    parser = _ArgumentParser(
        description="Geno - LLM-Native Programming Language", prog="geno"
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    subparsers = parser.add_subparsers(dest="command", help="Commands")
    parser.commands = subparsers.choices

    # Run command
    run_parser = subparsers.add_parser("run", help="Run a Geno file")
    run_parser.add_argument(
        "file", help="Source file to run, or - for a program on standard input"
    )
    run_parser.add_argument(
        "--entry",
        metavar="NAME",
        help="Run this function of the entry module instead of main",
    )
    run_parser.add_argument(
        "--no-check-examples", action="store_true", help="Skip example verification"
    )
    run_parser.add_argument(
        "--unsafe",
        action="store_true",
        help="Disable process sandbox (use direct interpreter)",
    )
    run_parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Execution timeout in seconds (default: 30)",
    )
    run_parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help=(
            "Maximum interpreter steps for --unsafe/--json "
            f"(default: {DEFAULT_INTERPRETER_MAX_STEPS})"
        ),
    )
    run_parser.add_argument(
        "--max-recursion-depth",
        type=_positive_int_arg,
        default=DEFAULT_MAX_RECURSION_DEPTH,
        help=(
            f"Maximum Geno call depth (default: {DEFAULT_MAX_RECURSION_DEPTH}). "
            "Exact with --unsafe and --json; the default lane stops several "
            "times deeper"
        ),
    )
    run_parser.add_argument(
        "--max-output-length",
        type=_positive_int_arg,
        default=100_000,
        help=(
            "Maximum output characters (default: 100000); always limited, so give "
            "a larger number for more"
        ),
    )
    run_parser.add_argument(
        "--max-collection-size",
        type=_non_negative_int_arg,
        default=10_000_000,
        help="Maximum string/list collection size (default: 10000000)",
    )
    run_parser.add_argument(
        "--max-integer-bits",
        type=_positive_int_arg,
        default=33_219,
        help="Maximum integer arithmetic bit length (default: 33219)",
    )
    run_parser.add_argument(
        "--max-memory-bytes",
        type=_non_negative_int_arg,
        default=DEFAULT_PROCESS_MAX_MEMORY_BYTES,
        help=(
            "Process sandbox memory limit in bytes (Darwin: VM growth budget "
            "above worker bootstrap); 0 disables "
            f"(default: {DEFAULT_PROCESS_MAX_MEMORY_BYTES})"
        ),
    )
    run_parser.add_argument(
        "--max-cpu-time",
        type=_positive_float_arg,
        default=None,
        help="Process sandbox CPU time limit in seconds (default: none)",
    )
    run_parser.add_argument(
        "--max-file-size-bytes",
        type=_non_negative_int_arg,
        default=None,
        help=(
            "Process sandbox per-file write limit in bytes, enforced by the "
            "isolated fs facade and RLIMIT_FSIZE where available; 0 disables "
            "file writes (default: 0, or 64 MiB with --cap fs)"
        ),
    )
    run_parser.add_argument(
        "--max-total-write-bytes",
        type=_non_negative_int_arg,
        default=None,
        help=(
            "Process sandbox limit on the bytes fs_write_text and "
            "fs_write_bytes may write in one run, examples and main together; "
            "0 disables file writes "
            "(default: 0, or 64 MiB with --cap fs)"
        ),
    )
    run_parser.add_argument(
        "--max-processes",
        type=_positive_int_arg,
        default=1,
        help="Process sandbox process/thread limit (default: 1)",
    )
    run_parser.add_argument(
        "--target",
        choices=["python-cli", "node-cli", "browser", "python-hosted"],
        help="Target platform for availability checking",
    )
    _add_grant_options(
        run_parser,
        isolated_run_cap_help(),
        "Let an isolated run granted --cap env read environment variable "
        "NAME with env_get/env_get_or (exact name, repeatable; default: "
        "none). cli_args() needs no allowed name. Default process-isolated "
        "mode only.",
    )
    run_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output result as JSON (uses embedding API)",
    )

    # Compile command
    compile_parser = subparsers.add_parser("compile", help="Compile to Python or JS")
    compile_parser.add_argument("file", help="Source file to compile")
    compile_parser.add_argument("-o", "--output", help="Output file (default: stdout)")
    compile_parser.add_argument(
        "--target",
        choices=["python", "js"],
        default="python",
        help="Compilation target (default: python)",
    )
    compile_parser.add_argument(
        "--profile",
        choices=["python-cli", "node-cli", "browser", "python-hosted"],
        help="Execution profile used for target-aware compile validation",
    )
    compile_parser.add_argument(
        "--esm",
        action="store_true",
        help="Emit ES module format (JS target only)",
    )
    compile_parser.add_argument(
        "--source-map",
        action="store_true",
        help="Emit a JavaScript source map sidecar (JS target with -o only)",
    )

    # Check command
    check_parser = subparsers.add_parser(
        "check", help="Check types and target compatibility"
    )
    check_parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help="Source files or projects to check, or - for standard input (default: .)",
    )
    check_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Output structured JSON",
    )
    check_parser.add_argument(
        "--target",
        choices=["python-cli", "node-cli", "browser", "python-hosted"],
        help="Target platform for availability and backend validation",
    )
    check_parser.add_argument(
        "--fix",
        action="store_true",
        help="Apply the unambiguous fixes the diagnostics carry, then check",
    )

    # Constraints command
    constrain_parser = subparsers.add_parser(
        "constrain",
        help="Inspect next-token constraints for a partial Geno prefix",
    )
    constrain_parser.add_argument(
        "prefix",
        nargs="?",
        help="Partial Geno source prefix. Reads from stdin if omitted.",
    )
    constrain_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Output structured JSON",
    )
    constrain_parser.add_argument(
        "--validate",
        action="store_true",
        help="Only validate whether the prefix can still be extended",
    )

    # Build command (compile to HTML for app mode)
    build_parser = subparsers.add_parser(
        "build", help="Build a Geno app (default: dist/ directory)"
    )
    build_parser.add_argument("file", help="Source file to build")
    build_parser.add_argument("-o", "--output", help="Output path (default: dist/)")
    build_parser.add_argument(
        "--single-file",
        action="store_true",
        help="Output a single self-contained HTML file instead of dist/",
    )
    build_parser.add_argument(
        "--width", type=int, default=800, help="Canvas width (default: 800)"
    )
    build_parser.add_argument(
        "--height", type=int, default=600, help="Canvas height (default: 600)"
    )
    build_parser.add_argument(
        "--title", default="Geno App", help="HTML page title (default: 'Geno App')"
    )
    build_parser.add_argument(
        "--source-map",
        action="store_true",
        help="Emit JavaScript source maps for browser debugging",
    )

    # Bundle command
    bundle_parser = subparsers.add_parser(
        "bundle", help="Bundle a Geno project into a JSON artifact"
    )
    bundle_parser.add_argument(
        "--config", default="geno.toml", help="Path to geno.toml (default: geno.toml)"
    )
    bundle_parser.add_argument("-o", "--output", help="Output file (default: stdout)")

    # Init command
    init_parser = subparsers.add_parser("init", help="Create a new Geno project")
    init_parser.add_argument("name", help="Project name (becomes directory name)")
    init_parser.add_argument(
        "--template",
        choices=["minimal", "cli", "web", "api", "lib"],
        default="minimal",
        help="Project template (default: minimal)",
    )

    # Test command
    test_parser = subparsers.add_parser(
        "test",
        help="Run example clauses and test blocks",
        description=(
            "Run example clauses and test blocks, through the interpreter by "
            "default. --backend python or js runs them in compiled code, and "
            "--backend all runs all three and reports any example whose "
            "outcome differs. --target applies platform availability checks; "
            "it does not select a backend. --properties also checks each "
            "eligible function against its own requires/ensures on generated "
            "inputs (experimental, interpreter only)."
        ),
    )
    test_parser.add_argument(
        "path", nargs="?", default=".", help="File or directory to test (default: .)"
    )
    test_parser.add_argument(
        "--filter", help="Filter functions by name pattern (glob syntax)"
    )
    test_parser.add_argument(
        "--target",
        choices=["python-cli", "node-cli", "browser", "python-hosted"],
        help=(
            "Typecheck availability against a target profile; --backend "
            "chooses where tests run"
        ),
    )
    test_parser.add_argument(
        "--backend",
        choices=["interpreter", "python", "js", "all"],
        default="interpreter",
        help=(
            "Where examples and test blocks run: the interpreter (default), "
            "compiled Python, compiled JavaScript (needs node), or all three "
            "with their outcomes compared"
        ),
    )
    _add_grant_options(
        test_parser,
        isolated_cap_help(
            "for the examples and test blocks, on every backend. Property checks "
            "get none"
        ),
        ALLOW_ENV_HELP,
    )
    test_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TEST_TIMEOUT,
        help=f"Execution timeout in seconds for each test/example (default: {DEFAULT_TEST_TIMEOUT:g})",
    )
    test_parser.add_argument(
        "--max-steps",
        type=int,
        default=DEFAULT_TEST_MAX_STEPS,
        help=(
            "Maximum interpreter steps per project/file test run "
            f"(default: {DEFAULT_TEST_MAX_STEPS})"
        ),
    )
    test_parser.add_argument(
        "--verbose", "-v", action="store_true", help="Show detailed results"
    )
    test_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Machine-readable JSON output",
    )
    test_parser.add_argument(
        "--fail-on-untested",
        action="store_true",
        help="Exit nonzero when any functions are marked @untested",
    )
    test_parser.add_argument(
        "--watch",
        "-w",
        action="store_true",
        help="Re-run tests on file changes (not with --json)",
    )
    test_parser.add_argument(
        "--properties",
        action="store_true",
        help=(
            "Also run contract-driven property checks (experimental): call each "
            "eligible function on generated arguments; inputs its requires "
            "rejects are discarded, and an ensures violation, any other panic "
            "(unless it has a panics example) or a resource limit fails it"
        ),
    )
    test_parser.add_argument(
        "--trials",
        type=_property_trials_arg,
        default=None,
        metavar="N",
        help=(
            "Generated inputs per function for --properties "
            f"(1-{MAX_PROPERTY_TRIALS}, default: {DEFAULT_PROPERTY_TRIALS})"
        ),
    )
    test_parser.add_argument(
        "--seed",
        type=_non_negative_int_arg,
        default=None,
        metavar="S",
        help=(
            "Random seed for --properties (default: "
            f"{DEFAULT_PROPERTY_SEED}); a failure prints the seed that reproduces it"
        ),
    )

    # Fmt command
    fmt_parser = subparsers.add_parser("fmt", help="Auto-format Geno source files")
    fmt_parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help="Files or directories to format (default: .), or - alone to format "
        "standard input to standard output",
    )
    fmt_mode = fmt_parser.add_mutually_exclusive_group()
    fmt_mode.add_argument(
        "--check",
        action="store_true",
        help="Check formatting without modifying (exit 1 if changes needed)",
    )
    fmt_mode.add_argument(
        "--diff",
        action="store_true",
        help="Show diff without modifying files",
    )

    # Migrate command
    migrate_parser = subparsers.add_parser(
        "migrate", help="Rewrite Geno 0.5 source for Geno 0.6"
    )
    migrate_parser.add_argument(
        "path", nargs="?", default=".", help="File or directory (default: .)"
    )
    migrate_mode = migrate_parser.add_mutually_exclusive_group()
    migrate_mode.add_argument(
        "--check",
        action="store_true",
        help="Report without modifying (exit 1 if anything needs migrating)",
    )
    migrate_mode.add_argument(
        "--diff",
        action="store_true",
        help="Show the rewrites as a diff without modifying files",
    )

    # Package manager commands
    subparsers.add_parser("install", help="Install dependencies from geno.toml")

    add_parser = subparsers.add_parser(
        "add", help="Add a dependency to geno.toml (resolves from index if no URL)"
    )
    add_parser.add_argument("name", help="Dependency name")
    add_parser.add_argument(
        "url", nargs="?", default=None, help="Git repository URL (optional if in index)"
    )
    add_ref = add_parser.add_mutually_exclusive_group()
    add_ref.add_argument(
        "--branch",
        default=None,
        help="Git branch (default: package index tag, or main for URL installs)",
    )
    add_ref.add_argument("--tag", default=None, help="Git tag, instead of a branch")

    remove_parser = subparsers.add_parser(
        "remove", help="Remove a dependency from geno.toml and uninstall it"
    )
    remove_parser.add_argument("name", help="Dependency name")

    search_parser = subparsers.add_parser("search", help="Search the package index")
    search_parser.add_argument("query", help="Search term")

    update_parser = subparsers.add_parser(
        "update", help="Update dependencies to latest commits"
    )
    update_parser.add_argument(
        "name",
        nargs="?",
        default=None,
        help="Dependency name (default: update all)",
    )

    # LSP server command
    lsp_parser = subparsers.add_parser(
        "lsp", help="Start the Language Server Protocol server"
    )
    lsp_parser.add_argument(
        "--tcp", action="store_true", help="Use TCP instead of stdio"
    )
    lsp_parser.add_argument(
        "--port", type=_port_arg, default=2087, help="TCP port (default: 2087)"
    )

    # MCP server command
    mcp_parser = subparsers.add_parser(
        "mcp", help="Start the Model Context Protocol (MCP) server over stdio"
    )
    mcp_parser.add_argument(
        "--root",
        default=None,
        help="Workspace root directory for path-based tools (default: current directory)",
    )
    mcp_parser.add_argument(
        "--read-only",
        action="store_true",
        default=False,
        help="Refuse disk writes in geno_fix and geno_fmt",
    )

    # Watch command
    watch_parser = subparsers.add_parser(
        "watch", help="Watch .geno files and re-run on changes"
    )
    watch_parser.add_argument(
        "path", nargs="?", default=".", help="File or directory to watch (default: .)"
    )
    watch_parser.add_argument(
        "--test",
        "-t",
        action="store_true",
        help="Re-run tests instead of running the program",
    )
    watch_parser.add_argument(
        "--filter",
        "-f",
        default=None,
        help="Filter pattern for tests (only with --test)",
    )
    watch_parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Verbose output",
    )
    watch_parser.add_argument(
        "--unsafe",
        action="store_true",
        help="Run changes with the direct interpreter instead of the default process sandbox",
    )
    _add_grant_options(
        watch_parser,
        "Grant a capability, as in geno run, or with --test as in geno test",
        ALLOW_ENV_HELP,
    )

    # Dev server command
    dev_parser = subparsers.add_parser(
        "dev", help="Start dev server with live-reload for browser targets"
    )
    dev_parser.add_argument(
        "path", nargs="?", default=".", help="File or directory (default: .)"
    )
    dev_parser.add_argument(
        "--port",
        "-p",
        type=_port_arg,
        default=3000,
        help="Server port (default: 3000)",
    )
    dev_parser.add_argument(
        "--width", type=int, default=800, help="Canvas width (default: 800)"
    )
    dev_parser.add_argument(
        "--height", type=int, default=600, help="Canvas height (default: 600)"
    )
    dev_parser.add_argument("--title", default="Geno App", help="HTML page title")

    # Doc generator
    doc_parser = subparsers.add_parser("doc", help="Generate HTML documentation")
    doc_parser.add_argument("path", help="Geno file or project directory")
    doc_parser.add_argument(
        "-o",
        "--output",
        default="docs.html",
        help="Output HTML file (default: docs.html)",
    )
    doc_parser.add_argument(
        "--title", default="Geno Documentation", help="Documentation title"
    )

    # REPL command (or default)
    repl_parser = subparsers.add_parser("repl", help="Start interactive REPL")
    _add_grant_options(
        repl_parser, isolated_cap_help("for the session"), ALLOW_ENV_HELP
    )

    # Hosted runtime command (cloud execution API — NOT for local app serving)
    # To run a local app with http_listen/http_route, use:
    # geno run app.geno --unsafe --cap serve
    serve_parser = subparsers.add_parser(
        "serve",
        help="Run the hosted HTTP runtime (cloud API with /healthz, /metrics, /run)",
        description=(
            "Run the hosted HTTP runtime (cloud execution API with /healthz, /metrics, /run). "
            "For local apps with http_listen/http_route, use "
            "'geno run app.geno --unsafe --cap serve' instead."
        ),
    )
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=_port_arg, default=8000)
    serve_parser.add_argument(
        "--service", default=os.getenv("GENO_SERVICE", "geno-api")
    )
    serve_parser.add_argument("--revision", default=os.getenv("GENO_REVISION"))
    serve_parser.add_argument(
        "--allow-capability",
        action="append",
        dest="capabilities",
        help="Capability allowed on POST /run. Repeatable.",
    )
    serve_parser.add_argument(
        "--allow-insecure",
        action="store_true",
        default=False,
        help="Allow non-loopback binding without GENO_API_KEY (unsafe).",
    )
    return parser


def _refuse_unknown_arguments(
    parser: _ArgumentParser, command: str | None, extra: Sequence[str]
) -> NoReturn:
    message = f"unrecognized arguments: {' '.join(extra)}"
    options = parser.commands.get(command or "", parser)
    for argument in extra:
        near = options.nearest_option(argument)
        if near is not None:
            message += f". Did you mean {near}?"
            break
    parser.error(message)


def dispatch_args(
    parser: _ArgumentParser,
    args: argparse.Namespace,
    extra: list[str],
) -> int | None:
    """Dispatch parsed CLI arguments to the selected command implementation.

    Returns the process exit status the command asks for, or ``None`` when it
    has none. Only ``run`` has one today: a declared ``Int`` ``main`` reports
    its result as a status rather than printing it.
    """
    _check_python_version(
        args.command,
        json_output=bool(getattr(args, "json_output", False)),
        path=getattr(args, "path", None),
    )

    # Only the 'run' command takes extra args: they are the program's own.
    if extra and args.command != "run":
        _refuse_unknown_arguments(parser, args.command, extra)

    if args.command == "run":
        caps = _granted_capabilities(parser, args)
        run_file = _command("run_file")
        run_status = run_file(
            args.file,
            check_examples=not args.no_check_examples,
            unsafe=args.unsafe,
            timeout=args.timeout,
            max_steps=args.max_steps,
            max_recursion_depth=args.max_recursion_depth,
            max_output_length=args.max_output_length,
            max_collection_size=args.max_collection_size,
            max_integer_bits=args.max_integer_bits,
            max_memory_bytes=(
                None if args.max_memory_bytes == 0 else args.max_memory_bytes
            ),
            max_cpu_time=args.max_cpu_time,
            max_file_size_bytes=args.max_file_size_bytes,
            max_total_write_bytes=args.max_total_write_bytes,
            max_processes=args.max_processes,
            capabilities=caps,
            target=getattr(args, "target", None),
            json_output=args.json_output,
            program_args=extra,
            allow_env=args.allow_env,
            entry=args.entry,
        )
        # `_command` resolves lazily, so the return type is not visible here.
        return cast("int | None", run_status)
    elif args.command == "compile":
        if args.target != "js":
            for flag, given in (("--esm", args.esm), ("--source-map", args.source_map)):
                if given:
                    parser.error(f"argument {flag}: requires --target js")
        compile_file = _command("compile_file")
        compile_file(
            args.file,
            args.output,
            target=args.target,
            esm=args.esm,
            source_map=args.source_map,
            profile=args.profile,
        )
    elif args.command == "build":
        build_app = _command("build_app")
        build_app(
            args.file,
            output=args.output,
            width=args.width,
            height=args.height,
            title=args.title,
            single_file=args.single_file,
            source_map=args.source_map,
        )
    elif args.command == "check":
        if args.fix and STDIN_ARGUMENT in args.paths:
            parser.error("argument --fix: standard input cannot be edited")
        check_paths = _command("check_paths")
        check_paths(
            args.paths,
            target=args.target,
            fix=args.fix,
            json_output=args.json_output,
        )
    elif args.command == "constrain":
        constrain_cli = _command("constrain_cli")
        constrain_cli(
            prefix=args.prefix,
            json_output=args.json_output,
            validate_only=args.validate,
        )
    elif args.command == "bundle":
        bundle_project = _command("bundle_project")
        bundle_project(args.config, args.output)
    elif args.command == "init":
        init_project = _command("init_project")
        init_project(args.name, template=args.template)
    elif args.command == "test":
        if not args.properties:
            # Silently ignoring them would hide a misconfigured CI job.
            for flag, value in (("--trials", args.trials), ("--seed", args.seed)):
                if value is not None:
                    parser.error(f"argument {flag}: requires --properties")
        run_tests = _command("run_tests")
        run_tests(
            args.path,
            filter_pattern=args.filter,
            verbose=args.verbose,
            json_output=args.json_output,
            watch=args.watch,
            target_name=getattr(args, "target", None),
            fail_on_untested=args.fail_on_untested,
            timeout=args.timeout,
            max_steps=args.max_steps,
            properties=args.properties,
            trials=args.trials,
            seed=args.seed,
            backend=args.backend,
            capabilities=_granted_capabilities(parser, args),
            allow_env=args.allow_env,
        )
    elif args.command == "fmt":
        if STDIN_ARGUMENT in args.paths and len(args.paths) > 1:
            parser.error("standard input (-) cannot be formatted with other paths")
        format_files = _command("format_files")
        format_files(args.paths, check=args.check, diff=args.diff)
    elif args.command == "migrate":
        migrate_files = _command("migrate_files")
        migrate_files(args.path, check=args.check, diff=args.diff)
    elif args.command == "dev":
        dev_server = _command("dev_server")
        dev_server(
            args.path,
            port=args.port,
            width=args.width,
            height=args.height,
            title=args.title,
        )
    elif args.command == "install":
        _command("pkg_install")()
    elif args.command == "add":
        pkg_add = _command("pkg_add")
        pkg_add(args.name, args.url, branch=args.branch, tag=args.tag)
    elif args.command == "remove":
        pkg_remove = _command("pkg_remove")
        pkg_remove(args.name)
    elif args.command == "search":
        pkg_search = _command("pkg_search")
        pkg_search(args.query)
    elif args.command == "update":
        pkg_update = _command("pkg_update")
        pkg_update(args.name)
    elif args.command == "lsp":
        start_lsp = _command("start_lsp")
        start_lsp(tcp=args.tcp, port=args.port)
    elif args.command == "mcp":
        start_mcp = _command("start_mcp")
        start_mcp(root=args.root, read_only=args.read_only)
    elif args.command == "serve":
        allowed_capabilities = _granted_capabilities(parser, args)
        serve_runtime = _command("serve_runtime")
        serve_runtime(
            host=args.host,
            port=args.port,
            service=args.service,
            revision=args.revision,
            capabilities=allowed_capabilities,
            allow_insecure=args.allow_insecure,
        )
    elif args.command == "watch":
        watch_run = _command("watch_run")
        watch_run(
            args.path,
            test_mode=args.test,
            filter_pattern=args.filter,
            verbose=args.verbose,
            unsafe=args.unsafe,
            capabilities=_granted_capabilities(parser, args),
            allow_env=args.allow_env,
        )
    elif args.command == "doc":
        generate_docs = _command("generate_docs")
        generate_docs(args.path, args.output, args.title)
    elif args.command == "repl":
        start_repl = _command("start_repl")
        start_repl(
            capabilities=_granted_capabilities(parser, args), allow_env=args.allow_env
        )
    elif args.command is None:
        _command("start_repl")()
    else:
        parser.print_help()

    return None


def main(argv: list[str] | None = None) -> int | None:
    """CLI entrypoint.

    Returns the exit status rather than raising it, so a program that ends with
    a normal nonzero result exits without a traceback.
    """
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    try:
        try:
            args, extra = parser.parse_known_args(argv)
            if args.command == "run":
                extra = _program_args(parser, argv)
            status = dispatch_args(parser, args, extra)
        finally:
            # Flush inside the guard, on sys.exit() too: buffered output whose
            # reader left would otherwise fail again at interpreter exit.
            _flush_stdout()
    except OSError as exc:
        if not is_lost_output(exc):
            raise
        return end_without_stdout(exc)
    except KeyboardInterrupt:
        # The commands have stopped their workers and servers on the way here.
        while True:
            try:
                return end_by_interrupt()
            except KeyboardInterrupt:  # a second Ctrl+C, just before it took effect
                pass
    return status


def _program_args(parser: _ArgumentParser, argv: list[str]) -> list[str]:
    """The arguments ``cli_args()`` returns in ``geno run``: all after a ``--``.

    Without a ``--`` they are the arguments after the file that Geno does not
    recognize, and one that looks like a mistyped option gets a warning. An
    unknown option where only Geno reads options is an error.

    argparse drops the first ``--`` but keeps a later one, which belongs to the
    program, so *argv* is what tells them apart.
    """
    args, unknown = parser.parse_known_args(_PlacedArgument.place(argv))
    file_at = args.file.position
    separator = argv.index("--") if "--" in argv else None
    if separator is not None and separator < file_at:
        return argv[file_at + 1 :]
    end = file_at if separator is None else separator
    lost = [
        argument
        for argument in unknown
        if isinstance(argument, _PlacedArgument)
        and argument.startswith("-")
        and argument.position < end
    ]
    if lost:
        _refuse_unknown_arguments(parser, args.command, lost)
    if separator is not None:
        return argv[separator + 1 :]
    for argument in unknown:
        near = parser.commands["run"].nearest_option(argument)
        if near is not None:
            print(
                f"Warning: {argument} goes to the program, because Geno has no "
                f"such option. Did you mean {near}? Write `--` before the "
                "program's own arguments to hide this warning.",
                file=sys.stderr,
            )
    return [str(argument) for argument in unknown]


def _flush_stdout() -> None:
    """Flush stdout unless a command already closed it (the LSP server does)."""
    stream = sys.stdout
    if stream is None or getattr(stream, "closed", False):
        return
    stream.flush()


if __name__ == "__main__":
    raise SystemExit(main())
