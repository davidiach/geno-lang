#!/usr/bin/env python3
"""Local CI workflow that mirrors the most useful hosted GitHub Actions gates."""

from __future__ import annotations

import argparse
import fnmatch
import os
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_CHECK_TARGETS = ("geno", "benchmark", "experiment", "analysis")
OPTIONAL_COLLECTION_TARGETS = (
    "geno/tests/test_backend_parity.py",
    "geno/tests/test_fuzzing.py",
    "geno/tests/test_property_based.py",
    "geno/tests/test_differential_fuzzing.py",
)
FUZZ_PROPERTY_TARGETS = (
    "geno/tests/test_property_based.py",
    "geno/tests/test_fuzzing.py",
    "geno/tests/test_differential_fuzzing.py",
)
PYTHON_BIN = sys.executable
MODES = ("changed", "targeted", "full", "optional", "release")
DEFAULT_BASE_REFS = ("origin/main", "origin/master", "main", "master")


@dataclass(frozen=True)
class Subsystem:
    """The validation a change to matching paths has to pass.

    ``patterns`` are ``fnmatch`` globs over repo-relative paths (``*`` crosses
    directories). ``tests`` are pytest targets and ``checks`` are names in
    ``CHECK_COMMANDS``. ``changed`` mode runs the union for every subsystem a
    diff touches.
    """

    name: str
    patterns: tuple[str, ...]
    tests: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()


# Validators a subsystem can ask for, in the order `changed` mode runs them.
CHECK_COMMANDS: dict[str, tuple[str, ...]] = {
    "prelude-bindings": (PYTHON_BIN, "scripts/update_prelude_bindings.py", "--check"),
    "builtin-parity": (PYTHON_BIN, "scripts/validate_builtin_parity.py"),
    "validate-spec": (PYTHON_BIN, "scripts/validate_spec.py"),
    "validate-supported-targets": (PYTHON_BIN, "scripts/validate_supported_targets.py"),
    "seeded-mistakes": (PYTHON_BIN, "scripts/seeded_mistakes.py", "--check"),
    "security-bounty": (PYTHON_BIN, "scripts/security_bounty.py"),
    "selfhost-parity": (PYTHON_BIN, "scripts/check_selfhost_parity.py"),
    "version-alignment": (PYTHON_BIN, "scripts/check_version_alignment.py"),
    "validate-dependencies": (PYTHON_BIN, "scripts/validate_dependencies.py"),
    "validate-benchmark": (
        PYTHON_BIN,
        "scripts/validate_benchmark.py",
        "--strict-budgets",
    ),
    "anytype-recovery-ratchet": (PYTHON_BIN, "scripts/check_anytype_recovery.py"),
    "ci-dx-ratchets": (PYTHON_BIN, "scripts/check_ci_dx_ratchets.py"),
    "release-gate-vscode": ("bash", "scripts/release-gate-vscode.sh"),
}

SUBSYSTEMS: tuple[Subsystem, ...] = (
    Subsystem(
        name="frontend",
        patterns=(
            "geno/lexer.py",
            "geno/tokens.py",
            "geno/parser*.py",
            "geno/ast_nodes.py",
            "geno/typechecker*.py",
            "geno/types.py",
            "geno/symbol_table.py",
            "geno/exhaustiveness.py",
            "geno/constraints.py",
            "geno/constructor_args.py",
            "geno/diagnostics.py",
            "geno/foreign_names.py",
            "geno/misspellings.py",
            "geno/float_promotion.py",
            "geno/format_spec.py",
            "geno/var_shadowing.py",
            "geno/source_lints.py",
            "geno/typed_lints.py",
            "geno/mutation_ownership.py",
            "geno/json_shape.py",
            "geno/typed_json.py",
            "geno/dependency_graph.py",
            "geno/_definition_index.py",
            "geno/entrypoint.py",
            "geno/stdlib_scope.py",
            "geno/version_support.py",
        ),
        tests=(
            "geno/tests/test_lexer.py",
            "geno/tests/test_parser.py",
            "geno/tests/test_typechecker.py",
            "geno/tests/test_ast_layer_coverage.py",
            "geno/tests/test_language_rule_diagnostics.py",
            "geno/tests/test_diagnostic_fixes.py",
            "geno/tests/test_language_contract.py",
            "geno/tests/test_parity.py",
            "geno/tests/test_error_recovery.py",
            "geno/tests/test_foreign_forms.py",
            "geno/tests/test_foreign_names.py",
            "geno/tests/test_foreign_syntax_hints.py",
            "geno/tests/test_misspelled_words.py",
            "geno/tests/test_missing_await.py",
            "geno/tests/test_qualified_names.py",
            "geno/tests/test_safe_fixes.py",
            "geno/tests/test_type_error_hints.py",
            "geno/tests/test_source_lints.py",
            "geno/tests/test_typed_lints.py",
        ),
        checks=("validate-spec", "seeded-mistakes", "anytype-recovery-ratchet"),
    ),
    Subsystem(
        name="backends",
        patterns=(
            "geno/interpreter.py",
            "geno/compiler.py",
            "geno/js_compiler.py",
            "geno/base_compiler.py",
            "geno/_runtime_support.py",
            "geno/_js_runtime_support.js",
            "geno/_js_generics.py",
            "geno/_module_names.py",
            "geno/_backend_fastpath.py",
            "geno/_prelude_bindings.py",
            "geno/runtime_prelude.py",
            "geno/js_runtime_prelude.py",
            "geno/values.py",
            "geno/value_copy.py",
            "geno/nested_walk.py",
            "geno/copy_elision.py",
            "geno/written_variables.py",
            "geno/tail_calls.py",
            "geno/backend_contract.py",
            "geno/compiled_tests.py",
            "geno/panic_outcome.py",
            "geno/runtime_report.py",
            "geno/exit_status.py",
            "geno/json_encoding.py",
            "geno/extern.py",
            "geno/property_check.py",
            "geno/harness.py",
        ),
        tests=(
            "geno/tests/test_backend_parity.py",
            "geno/tests/test_parity.py",
            "geno/tests/test_backend_contracts.py",
            "geno/tests/test_interpreter.py",
            "geno/tests/test_compiler.py",
            "geno/tests/test_js_compiler.py",
            "geno/tests/test_copy_elision.py",
            "geno/tests/test_written_variables.py",
            "geno/tests/test_in_place_growth.py",
            "geno/tests/test_ast_layer_coverage.py",
            "geno/tests/test_compiled_capabilities.py",
            "geno/tests/test_builtin_fail_closed.py",
            "geno/tests/test_python_prelude_bindings.py",
        ),
        checks=("prelude-bindings", "builtin-parity"),
    ),
    Subsystem(
        name="builtins",
        patterns=(
            "geno/builtin_*.py",
            "geno/builtins.py",
            "geno/capabilities.py",
            "geno/host_names.py",
            "geno/target_profile.py",
            "geno/target_validation.py",
            "geno/targets.toml",
            "targets.toml",
        ),
        tests=(
            "geno/tests/test_builtin_metadata.py",
            "geno/tests/test_builtin_fail_closed.py",
            "geno/tests/test_builtins.py",
            "geno/tests/test_capability_docs.py",
            "geno/tests/test_capabilities.py",
            "geno/tests/test_compiled_capabilities.py",
            "geno/tests/test_python_prelude_bindings.py",
            "geno/tests/test_target_validation.py",
            "geno/tests/test_backend_contracts.py",
        ),
        checks=(
            "prelude-bindings",
            "builtin-parity",
            "validate-spec",
            "validate-supported-targets",
        ),
    ),
    Subsystem(
        name="security",
        patterns=(
            "geno/sandbox.py",
            "geno/isolated_host.py",
            "geno/api.py",
            "geno/server.py",
            "geno/_serve.py",
            "geno/host_grant.py",
            "geno/execution_limits.py",
            "geno/_darwin_resource.py",
            "geno/_parent_death.py",
            "geno/monitoring.py",
            "geno/tests/security_corpus/*",
            "scripts/security_bounty.py",
            "SECURITY.md",
            "Dockerfile",
            "docker-compose.yml",
            ".dockerignore",
        ),
        tests=(
            "geno/tests/test_security.py",
            "geno/tests/test_security_attacks.py",
            "geno/tests/test_security_audit.py",
            "geno/tests/test_security_corpus.py",
            "geno/tests/test_security_docs.py",
            "geno/tests/test_sandbox_config.py",
            "geno/tests/test_capabilities.py",
            "geno/tests/test_capability_denial_diagnostics.py",
            "geno/tests/test_builtin_fail_closed.py",
            "geno/tests/test_api.py",
            "geno/tests/test_env.py",
            "geno/tests/test_host_grant.py",
            "geno/tests/test_isolated_host.py",
            "geno/tests/test_isolated_run_capabilities.py",
        ),
        checks=("security-bounty",),
    ),
    Subsystem(
        name="tooling",
        patterns=(
            "geno/__init__.py",
            "geno/__main__.py",
            "geno/_version.py",
            "geno/_cli_format.py",
            "geno/cli/*",
            "geno/formatter.py",
            "geno/package_*.py",
            "geno/packages.json",
            "geno/project_*.py",
            "geno/module_resolver.py",
            "geno/source_files.py",
            "geno/stdin_source.py",
            "geno/workspace_boundary.py",
            "geno/manifest*.py",
            "geno/lockfile.py",
            "geno/init.py",
            "geno/repl.py",
            "geno/test_runner.py",
            "geno/doc_generator.py",
            "geno/mcp_server.py",
            "geno/migrate.py",
            "geno/py.typed",
        ),
        tests=(
            "geno/tests/test_cli.py",
            "geno/tests/test_cli_commands.py",
            "geno/tests/test_doc_generator.py",
            "geno/tests/test_formatter.py",
            "geno/tests/test_tooling.py",
            "geno/tests/test_test_runner.py",
            "geno/tests/test_mcp_server.py",
            "geno/tests/test_project_resolution_consistency.py",
            "geno/tests/test_source_files.py",
        ),
        checks=("version-alignment",),
    ),
    Subsystem(
        name="lsp",
        patterns=("geno/lsp_*.py",),
        tests=(
            "geno/tests/test_lsp.py",
            "geno/tests/test_lsp_cache.py",
            "geno/tests/test_lsp_helpers.py",
            "geno/tests/test_lsp_rename.py",
            "geno/tests/test_lsp_typed.py",
        ),
    ),
    Subsystem(
        name="vscode",
        patterns=("vscode-geno/*", "scripts/release-gate-vscode.sh"),
        tests=(
            "geno/tests/test_vscode_extension_manifest.py",
            "geno/tests/test_vscode_snippets.py",
        ),
        checks=("version-alignment", "release-gate-vscode"),
    ),
    Subsystem(
        name="stdlib",
        patterns=("geno/std/*",),
        tests=(
            "geno/tests/test_stdlib.py",
            "geno/tests/test_coherent_stdlib.py",
        ),
        checks=("validate-spec", "selfhost-parity"),
    ),
    Subsystem(
        name="selfhost",
        patterns=("selfhost/*", "scripts/check_selfhost_parity.py"),
        tests=("geno/tests/test_check_selfhost_parity_script.py",),
        checks=("selfhost-parity",),
    ),
    Subsystem(
        name="docs",
        patterns=(
            "docs/*",
            "README.md",
            "CHANGELOG.md",
            "spec.json",
            "conformance/*",
            "examples/*",
            "website/*",
            "scripts/validate_spec.py",
            "scripts/validate_supported_targets.py",
            "scripts/run_conformance.py",
            "scripts/release_gate_apps.py",
            "scripts/seeded_mistakes.py",
        ),
        tests=(
            "geno/tests/test_docs_snippets.py",
            "geno/tests/test_capability_docs.py",
            "geno/tests/test_language_contract.py",
            "geno/tests/test_security_docs.py",
            "geno/tests/test_deploy_guides.py",
            "geno/tests/test_release_runbook.py",
            "geno/tests/test_reference_apps.py",
            "geno/tests/test_conformance_runner.py",
            "geno/tests/test_validate_spec_script.py",
            "geno/tests/test_validate_supported_targets_script.py",
            "geno/tests/test_website_build_script.py",
        ),
        checks=("validate-spec", "validate-supported-targets", "seeded-mistakes"),
    ),
    Subsystem(
        name="research",
        patterns=(
            "benchmark/*",
            "benchmarks/*",
            "experiment/*",
            "analysis/*",
            "perf-budgets.toml",
            "scripts/analyze_results.py",
            "scripts/check_perf_ratchets.py",
            "scripts/publish_benchmark_results.py",
            "scripts/run_experiment.py",
            "scripts/validate_benchmark.py",
        ),
        tests=(
            "geno/tests/test_llm_benchmark.py",
            "geno/tests/test_benchmark_python_solutions.py",
            "geno/tests/test_analysis_statistics.py",
            "geno/tests/test_run_experiment_script.py",
            "geno/tests/test_perf_ratchets_script.py",
        ),
        checks=("validate-benchmark", "seeded-mistakes"),
    ),
    Subsystem(
        name="ci",
        patterns=(
            ".github/*",
            ".pre-commit-config.yaml",
            "Makefile",
            "noxfile.py",
            "mypy-tests.ini",
            "AGENTS.md",
            "CONTRIBUTING.md",
            "scripts/__init__.py",
            "scripts/local_ci.py",
            "scripts/check_ci_dx_ratchets.py",
            "scripts/check_anytype_recovery.py",
            "scripts/check_pr_metadata.py",
            "scripts/pytest_shard.py",
            "scripts/check_external_apps.py",
            "geno/tests/conftest.py",
            "geno/tests/__init__.py",
            "geno/tests/_script_runner.py",
            "geno/tests/project_resolution_fixture_helpers.py",
        ),
        tests=(
            "geno/tests/test_local_ci_script.py",
            "geno/tests/test_ci_dx_ratchets_script.py",
            "geno/tests/test_check_pr_metadata_script.py",
            "geno/tests/test_anytype_recovery_ratchet.py",
            "geno/tests/test_pytest_shard_script.py",
            "geno/tests/test_scheduled_quality_workflow.py",
            "geno/tests/test_external_apps.py",
        ),
        checks=("ci-dx-ratchets",),
    ),
    Subsystem(
        name="packaging",
        patterns=(
            "pyproject.toml",
            "requirements*",
            "Dockerfile",
            ".dockerignore",
            "scripts/audit_release_lock.py",
            "scripts/check_version_alignment.py",
            "scripts/release-gate-*.sh",
            "scripts/smoke_*.py",
            "scripts/update_prelude_bindings.py",
            "scripts/validate_builtin_parity.py",
            "scripts/validate_dependencies.py",
        ),
        tests=(
            "geno/tests/test_packaging.py",
            "geno/tests/test_version_alignment_script.py",
            "geno/tests/test_validate_dependencies_script.py",
            "geno/tests/test_validate_builtin_parity_script.py",
            "geno/tests/test_audit_release_lock_script.py",
            "geno/tests/test_ci_dx_ratchets_script.py",
        ),
        checks=("version-alignment", "validate-dependencies", "ci-dx-ratchets"),
    ),
    # Changed tests run directly. Fixtures and support modules run their consumers.
    Subsystem(name="tests", patterns=("geno/tests/test_*.py",)),
    Subsystem(
        name="typechecker-goldens",
        patterns=("geno/tests/golden/typechecker/*",),
        tests=("geno/tests/test_typechecker_semantic_golden.py",),
    ),
    Subsystem(
        name="fuzzing",
        patterns=("geno/tests/fuzzing/*",),
        tests=(
            "geno/tests/test_differential_fuzzing.py",
            "geno/tests/test_backend_parity.py",
        ),
    ),
)

PRODUCT_PATTERNS = ("geno/*",)
TEST_PATTERNS = ("geno/tests/*",)

# Tracked files that no check reads.
UNVALIDATED_PATTERNS = (
    "LICENSE",
    "CODE_OF_CONDUCT.md",
    "GOVERNANCE.md",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
    "selfhost/SCOPE.md",
    "*/README.md",
)


@dataclass(frozen=True)
class Step:
    """One local CI step."""

    name: str
    command: tuple[str, ...] | None = None
    runner: Callable[[], int] | None = None
    env: Mapping[str, str] | None = None
    soft_fail_issue: str | None = None


@dataclass(frozen=True)
class StepResult:
    """Execution result for a step."""

    name: str
    status: str
    exit_code: int
    soft_fail_issue: str | None = None


def _repo_display(path: Path) -> str:
    """Return a stable display path relative to the repo when possible."""
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path.resolve())


def _has_python_files(path: Path) -> bool:
    """Return whether a directory contains Python files."""
    return any(child.is_file() for child in path.rglob("*.py"))


def _normalize_input_paths(paths: Sequence[str]) -> list[Path]:
    """Resolve and validate CLI path arguments."""
    normalized: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = (REPO_ROOT / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if not candidate.exists():
            raise ValueError(f"Path does not exist: {raw}")
        if candidate in seen:
            continue
        normalized.append(candidate)
        seen.add(candidate)
    return normalized


def _python_targets(paths: Sequence[Path]) -> list[str]:
    """Filter user-provided paths to Python-bearing targets."""
    targets: list[str] = []
    for path in paths:
        if (path.is_file() and path.suffix == ".py") or (
            path.is_dir() and _has_python_files(path)
        ):
            targets.append(_repo_display(path))
    return targets


def _security_targets(paths: Sequence[str]) -> list[str]:
    """Limit security linting to repo code, not docs or unrelated directories."""
    return [
        path
        for path in paths
        if path.replace("\\", "/") == "geno"
        or path.replace("\\", "/").startswith("geno/")
    ]


def _pytest_targets(targets: Sequence[str]) -> list[str]:
    """Resolve and validate pytest target arguments."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in targets:
        base = raw.split("::", 1)[0]
        resolved = _normalize_input_paths([base])[0]
        display = _repo_display(resolved)
        suffix = raw[len(base) :]
        target = f"{display}{suffix}"
        if target in seen:
            continue
        normalized.append(target)
        seen.add(target)
    return normalized


def _compileall_step(name: str, targets: Sequence[str]) -> Step:
    """Build a compileall step with an isolated pycache."""
    env = dict(os.environ)
    env["PYTHONPYCACHEPREFIX"] = os.path.join(
        tempfile.gettempdir(),
        "geno_local_ci_pycache",
    )
    return Step(
        name=name,
        command=(PYTHON_BIN, "-m", "compileall", "-q", *targets),
        env=env,
    )


def _check_examples() -> int:
    """Run `geno check` across top-level examples."""
    example_files = sorted((REPO_ROOT / "examples").glob("*.geno"))
    for example in example_files:
        cmd = [PYTHON_BIN, "-m", "geno", "check", _repo_display(example)]
        result = subprocess.run(cmd, cwd=REPO_ROOT, check=False)  # noqa: S603
        if result.returncode != 0:
            return result.returncode
    return 0


def build_targeted_steps(
    changed_paths: Sequence[str],
    tests: Sequence[str],
    *,
    typecheck_tests: bool = True,
) -> list[Step]:
    """Build a scoped local validation plan for touched files.

    The production mypy profile excludes ``geno/tests/``; pass
    ``typecheck_tests=False`` to keep test files out of the mypy step too.
    """
    normalized_paths = _normalize_input_paths(changed_paths)
    python_targets = _python_targets(normalized_paths)
    pytest_targets = _pytest_targets(tests)
    mypy_targets = [
        target
        for target in python_targets
        if typecheck_tests or not target.replace("\\", "/").startswith("geno/tests/")
    ]

    steps: list[Step] = []
    if python_targets:
        steps.extend(
            [
                Step(
                    name="ruff-check-targeted",
                    command=(PYTHON_BIN, "-m", "ruff", "check", *python_targets),
                ),
                Step(
                    name="ruff-format-targeted",
                    command=(
                        PYTHON_BIN,
                        "-m",
                        "ruff",
                        "format",
                        "--check",
                        *python_targets,
                    ),
                ),
                *(
                    [
                        Step(
                            name="mypy-targeted",
                            command=(
                                PYTHON_BIN,
                                "-m",
                                "mypy",
                                *mypy_targets,
                                "--ignore-missing-imports",
                                "--no-error-summary",
                                # Imports are analysed but only the named
                                # files are reported. With "skip" every
                                # imported name is Any, which reports
                                # no-any-return errors the full profile
                                # does not have.
                                "--follow-imports=silent",
                            ),
                        )
                    ]
                    if mypy_targets
                    else []
                ),
                _compileall_step("compileall-targeted", python_targets),
            ]
        )
        security_targets = _security_targets(python_targets)
        if security_targets:
            steps.append(
                Step(
                    name="ruff-security-targeted",
                    command=(
                        PYTHON_BIN,
                        "-m",
                        "ruff",
                        "check",
                        *security_targets,
                        "--select",
                        "S",
                        "--ignore",
                        "S101",
                    ),
                )
            )

    if pytest_targets:
        steps.append(
            Step(
                name="pytest-targeted",
                command=(PYTHON_BIN, "-m", "pytest", "-q", *pytest_targets),
            )
        )

    if not steps:
        raise ValueError(
            "No runnable local CI steps were selected. Provide Python paths and/or pytest targets."
        )
    return steps


def _no_test_changed() -> int:
    print("The diff changes product code under geno/ and no file under geno/tests/.")
    return 1


def _matches(path: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def subsystems_for(path: str) -> list[Subsystem]:
    """Return every subsystem whose patterns match a repo-relative path."""
    normalized = path.replace("\\", "/")
    return [
        subsystem
        for subsystem in SUBSYSTEMS
        if _matches(normalized, subsystem.patterns)
    ]


def is_unvalidated(path: str) -> bool:
    """Return whether a tracked path is deliberately outside every subsystem."""
    return _matches(path.replace("\\", "/"), UNVALIDATED_PATTERNS)


def _git_output(*args: str) -> bytes:
    result = subprocess.run(  # noqa: S603
        ("git", *args),  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(
            f"git {' '.join(args)} failed: {os.fsdecode(result.stderr).strip()}"
        )
    return result.stdout


def _default_base_ref() -> str:
    for candidate in DEFAULT_BASE_REFS:
        probe = subprocess.run(  # noqa: S603
            ("git", "rev-parse", "--verify", "--quiet", candidate),  # noqa: S607
            cwd=REPO_ROOT,
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            return candidate
    return "HEAD"


def changed_paths(base: str | None = None) -> list[str]:
    """List paths that differ from the merge base with *base*, plus untracked."""
    merge_base = (
        _git_output("merge-base", base or _default_base_ref(), "HEAD")
        .decode("ascii")
        .strip()
    )
    # Both sides of a rename can contribute tests. NUL records preserve Git paths
    # containing non-ASCII characters, embedded newlines or quotes.
    tracked = _git_output("diff", "--no-renames", "--name-only", "-z", merge_base)
    untracked = _git_output("ls-files", "--others", "--exclude-standard", "-z")
    return sorted(
        {os.fsdecode(path) for path in (tracked + untracked).split(b"\0") if path}
    )


def _changed_example_steps(paths: Sequence[str]) -> list[Step]:
    """Type-check an example project once, or its changed standalone files."""
    targets: set[Path] = set()
    for path in paths:
        relative = Path(path)
        if not relative.parts or relative.parts[0] != "examples":
            continue
        if relative.suffix != ".geno" and relative.name != "geno.toml":
            continue
        project = next(
            (
                parent
                for parent in relative.parents
                if parent != Path(".") and (REPO_ROOT / parent / "geno.toml").is_file()
            ),
            None,
        )
        if project is not None:
            targets.add(project)
        elif (REPO_ROOT / relative).is_file():
            targets.add(relative)
    return [
        Step(
            name=f"example-check {target.as_posix()}",
            command=(PYTHON_BIN, "-m", "geno", "check", target.as_posix()),
        )
        for target in sorted(targets)
    ]


def build_changed_steps(paths: Sequence[str]) -> list[Step]:
    """Build the validation plan a set of changed paths calls for."""
    if not paths:
        raise ValueError("No changed paths: nothing to validate.")

    unmapped: list[str] = []
    selected: list[Subsystem] = []
    for path in paths:
        matches = subsystems_for(path)
        if not matches and not is_unvalidated(path):
            unmapped.append(path)
        for subsystem in matches:
            if subsystem not in selected:
                selected.append(subsystem)
    if unmapped:
        raise ValueError(
            "No subsystem in scripts/local_ci.py covers: "
            + ", ".join(unmapped)
            + ". Add each path to SUBSYSTEMS (or UNVALIDATED_PATTERNS), or to "
            ".gitignore if it is build output."
        )

    existing = [path for path in paths if (REPO_ROOT / path).is_file()]
    tests: list[str] = []
    for target in (
        *(test for subsystem in selected for test in subsystem.tests),
        *(path for path in existing if _matches(path, ("geno/tests/test_*.py",))),
    ):
        if target not in tests:
            tests.append(target)
    wanted_checks = {check for subsystem in selected for check in subsystem.checks}
    # The debt budgets count every production Python file, so a new untyped
    # function or broad handler anywhere moves them.
    if any(
        path.endswith(".py") and not _matches(path, TEST_PATTERNS) for path in paths
    ):
        wanted_checks.add("ci-dx-ratchets")

    print(f"Changed paths: {len(paths)}")
    print("Subsystems: " + (", ".join(s.name for s in selected) or "none"))

    steps: list[Step] = []
    python_paths = [path for path in existing if path.endswith(".py")]
    if python_paths or tests:
        steps.extend(
            replace(step, name=step.name.replace("-targeted", "-changed"))
            for step in build_targeted_steps(python_paths, tests, typecheck_tests=False)
        )
    steps.extend(
        Step(name=name, command=command, env={"PYTHON": PYTHON_BIN})
        for name, command in CHECK_COMMANDS.items()
        if name in wanted_checks
    )
    steps.extend(_changed_example_steps(paths))
    changes_product = any(
        _matches(path, PRODUCT_PATTERNS) and not _matches(path, TEST_PATTERNS)
        for path in paths
    )
    if changes_product and not any(_matches(path, TEST_PATTERNS) for path in paths):
        steps.append(
            Step(
                name="tests-accompany-change",
                runner=_no_test_changed,
                soft_fail_issue="product code changed and no test did",
            )
        )
    if not steps:
        raise ValueError("The changed paths select no validation steps.")
    return steps


def build_full_steps() -> list[Step]:
    """Build the repo-wide local CI plan."""
    repo_targets = tuple(REPO_CHECK_TARGETS)
    return [
        Step(
            name="ruff-check-full",
            command=(PYTHON_BIN, "-m", "ruff", "check", *repo_targets),
        ),
        Step(
            name="ruff-format-full",
            command=(PYTHON_BIN, "-m", "ruff", "format", "--check", *repo_targets),
        ),
        Step(
            name="mypy-full",
            command=(
                PYTHON_BIN,
                "-m",
                "mypy",
                "geno/",
                "--ignore-missing-imports",
                "--no-error-summary",
            ),
        ),
        Step(
            name="anytype-recovery-ratchet",
            command=(PYTHON_BIN, "scripts/check_anytype_recovery.py"),
        ),
        Step(
            name="ci-dx-ratchets",
            command=(PYTHON_BIN, "scripts/check_ci_dx_ratchets.py"),
        ),
        Step(
            name="ruff-security-full",
            command=(
                PYTHON_BIN,
                "-m",
                "ruff",
                "check",
                "geno/",
                "--select",
                "S",
                "--ignore",
                "S101",
            ),
        ),
        Step(
            name="pytest-full",
            command=(
                PYTHON_BIN,
                "-m",
                "pytest",
                "geno/tests/",
                "-q",
                "--tb=short",
                "--cov=geno",
                "--cov-report=term",
                "--cov-fail-under=80",
                "--timeout=60",
            ),
        ),
        Step(name="examples-check", runner=_check_examples),
    ]


def build_optional_steps() -> list[Step]:
    """Build the opt-in fuzz and property local CI plan."""
    return [
        Step(
            name="optional-test-collection",
            command=(
                PYTHON_BIN,
                "-m",
                "pytest",
                "--collect-only",
                *OPTIONAL_COLLECTION_TARGETS,
                "-q",
            ),
        ),
        Step(
            name="fuzz-property-tests",
            command=(
                PYTHON_BIN,
                "-m",
                "pytest",
                *FUZZ_PROPERTY_TARGETS,
                "-q",
                "--tb=short",
                "--timeout=60",
            ),
        ),
    ]


def build_release_steps() -> list[Step]:
    """Build the release-sensitive local CI plan."""
    full_steps = build_full_steps()
    quality_steps = [step for step in full_steps if step.name != "examples-check"]
    examples_step = next(step for step in full_steps if step.name == "examples-check")
    release_gate_env = {"PYTHON": PYTHON_BIN}

    return [
        Step(
            name="version-alignment",
            command=(PYTHON_BIN, "scripts/check_version_alignment.py"),
        ),
        Step(
            name="dependency-lock-gate",
            command=(
                PYTHON_BIN,
                "scripts/validate_dependencies.py",
                "--check-installs",
            ),
        ),
        Step(
            name="release-gate-templates",
            command=("bash", "scripts/release-gate-templates.sh"),
            env=release_gate_env,
        ),
        Step(
            name="release-gate-vscode",
            command=CHECK_COMMANDS["release-gate-vscode"],
            env=release_gate_env,
        ),
        Step(
            name="release-gate-apps",
            command=(PYTHON_BIN, "scripts/release_gate_apps.py"),
        ),
        Step(
            name="builtin-parity",
            command=(PYTHON_BIN, "scripts/validate_builtin_parity.py"),
        ),
        Step(
            name="validate-spec",
            command=(PYTHON_BIN, "scripts/validate_spec.py"),
        ),
        Step(
            name="language-conformance",
            command=(
                PYTHON_BIN,
                "scripts/run_conformance.py",
                "--all-retained",
                "--target",
                "all",
                "--require-node",
            ),
        ),
        Step(
            name="validate-supported-targets",
            command=(PYTHON_BIN, "scripts/validate_supported_targets.py"),
        ),
        *quality_steps,
        examples_step,
        Step(
            name="selfhost-parity",
            command=(PYTHON_BIN, "scripts/check_selfhost_parity.py"),
        ),
        Step(
            name="validate-benchmark",
            command=(PYTHON_BIN, "scripts/validate_benchmark.py", "--strict-budgets"),
        ),
    ]


def _format_command(step: Step) -> str:
    """Render a human-readable command string for logs."""
    if step.command is not None:
        return " ".join(shlex.quote(part) for part in step.command)
    if step.runner is not None:
        return f"<python:{step.runner.__name__}>"
    raise ValueError(f"Step {step.name} has no command or runner")


def _execute_step(step: Step, dry_run: bool) -> StepResult:
    """Run one step and classify the result."""
    command_text = _format_command(step)
    print(f"\n==> {step.name}")
    print(command_text)
    if dry_run:
        return StepResult(
            name=step.name,
            status="DRY-RUN",
            exit_code=0,
            soft_fail_issue=step.soft_fail_issue,
        )

    if step.command is not None:
        result = subprocess.run(  # noqa: S603
            step.command,
            cwd=REPO_ROOT,
            env=dict(os.environ, **(step.env or {})),
            check=False,
        )
        exit_code = result.returncode
    elif step.runner is not None:
        exit_code = step.runner()
    else:
        raise ValueError(f"Step {step.name} has no command or runner")

    if exit_code == 0:
        return StepResult(step.name, "PASS", 0, step.soft_fail_issue)
    if step.soft_fail_issue is not None:
        return StepResult(step.name, "KNOWN-RED", exit_code, step.soft_fail_issue)
    return StepResult(step.name, "FAIL", exit_code, step.soft_fail_issue)


def _print_summary(results: Sequence[StepResult]) -> None:
    """Print a concise run summary."""
    print("\nSummary")
    for result in results:
        suffix = (
            f" ({result.soft_fail_issue})"
            if result.status == "KNOWN-RED" and result.soft_fail_issue
            else ""
        )
        print(f"- {result.status}: {result.name}{suffix}")


def run_steps(
    steps: Sequence[Step],
    dry_run: bool = False,
    keep_going: bool = False,
) -> int:
    """Run steps, stopping at the first hard failure unless requested otherwise."""
    results: list[StepResult] = []
    for step in steps:
        result = _execute_step(step, dry_run=dry_run)
        results.append(result)
        if result.status == "FAIL" and not keep_going:
            break
    _print_summary(results)
    failures = [result for result in results if result.status == "FAIL"]
    return 1 if failures else 0


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run local CI workflows that mirror hosted release checks."
    )

    def add_dry_run_flag(
        target: argparse.ArgumentParser,
        *,
        default: bool | str = False,
    ) -> None:
        target.add_argument(
            "--dry-run",
            action="store_true",
            default=default,
            help="Print the planned commands without running them.",
        )

    def add_keep_going_flag(
        target: argparse.ArgumentParser,
        *,
        default: bool | str = False,
    ) -> None:
        target.add_argument(
            "--keep-going",
            action="store_true",
            default=default,
            help="Run every selected step even after a hard failure.",
        )

    add_dry_run_flag(parser)
    add_keep_going_flag(parser)

    subparsers = parser.add_subparsers(dest="mode", required=True)

    changed = subparsers.add_parser(
        "changed",
        help="Validate what the current diff touches: lint, types, the tests "
        "and validators of every subsystem it changes.",
    )
    add_dry_run_flag(changed, default=argparse.SUPPRESS)
    add_keep_going_flag(changed, default=argparse.SUPPRESS)
    changed.add_argument(
        "--base",
        default=None,
        help="Ref to diff against (default: the first of "
        + ", ".join(DEFAULT_BASE_REFS)
        + " that exists).",
    )

    targeted = subparsers.add_parser(
        "targeted",
        help="Run a scoped local gate for touched files and explicit pytest targets.",
    )
    add_dry_run_flag(targeted, default=argparse.SUPPRESS)
    add_keep_going_flag(targeted, default=argparse.SUPPRESS)
    targeted.add_argument(
        "--paths",
        nargs="*",
        default=[],
        help="Changed Python-bearing files or directories to lint/typecheck/compile.",
    )
    targeted.add_argument(
        "--tests",
        nargs="*",
        default=[],
        help="Explicit pytest targets for the changed subsystem.",
    )

    full = subparsers.add_parser(
        "full",
        help="Run the repo-wide local gate.",
    )
    add_dry_run_flag(full, default=argparse.SUPPRESS)
    add_keep_going_flag(full, default=argparse.SUPPRESS)
    optional = subparsers.add_parser(
        "optional",
        help="Run opt-in optional fuzz and property checks.",
    )
    add_dry_run_flag(optional, default=argparse.SUPPRESS)
    add_keep_going_flag(optional, default=argparse.SUPPRESS)
    release = subparsers.add_parser(
        "release",
        help="Run the release-sensitive local gate, including benchmark and template checks.",
    )
    add_dry_run_flag(release, default=argparse.SUPPRESS)
    add_keep_going_flag(release, default=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    args = _parse_args(argv or sys.argv[1:])
    if args.mode == "changed":
        try:
            steps = build_changed_steps(changed_paths(args.base))
        except ValueError as error:
            print(f"local_ci changed: {error}", file=sys.stderr)
            return 2
    elif args.mode == "targeted":
        steps = build_targeted_steps(args.paths, args.tests)
    elif args.mode == "full":
        steps = build_full_steps()
    elif args.mode == "optional":
        steps = build_optional_steps()
    else:
        steps = build_release_steps()
    return run_steps(
        steps,
        dry_run=args.dry_run,
        keep_going=args.keep_going,
    )


if __name__ == "__main__":
    raise SystemExit(main())
