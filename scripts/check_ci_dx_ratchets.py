#!/usr/bin/env python3
"""Check CI/DX hardening ratchets against tracked debt budgets."""

from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence, cast

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
PYTHON_DEBT_TARGETS = ("geno", "benchmark", "experiment", "analysis", "scripts")
EXCLUDED_DEBT_PREFIXES = (("geno", "tests"),)

RUFF_GLOBAL_IGNORE_BUDGET = 22
RUFF_PER_FILE_IGNORE_BUDGET = 24
TYPE_IGNORE_BUDGET = 41
UNTYPED_FUNCTION_BUDGET = 421
# +1 for the compiled http_listen handler boundary (H-03): a compiled Geno
# route handler can raise anything, so a broad `except Exception` that returns
# a generic 500 (and never leaks a traceback to the client) is required.
# +1 for the compiled Python uncaught-failure reporter (proposal 0018):
# `_geno_report_uncaught` formats the message and the Geno frames under two
# broad handlers so a failure in either still prints the report, never a host
# traceback; one fit within the previous slack.
# +1 for the extern function boundary (proposal 0025): importing a binding's
# module and calling the host function run arbitrary host code, so one broad
# handler in `_geno_extern_invoke` turns whatever it raises into a Geno panic
# that names the extern.
BROAD_EXCEPTION_HANDLER_BUDGET = 56
PRODUCTION_MYPY_REQUIRED_FLAGS = (
    "warn_return_any",
    "warn_unused_configs",
    "check_untyped_defs",
)
PRODUCTION_MYPY_OVERRIDE_MODULES = frozenset(
    {"tomli", "tomllib", "lsprotocol", "pygls.*"}
)
# AGENTS.md is injected into every agent session. Raising this needs the same
# evidence a new dependency would: show the text changes outcomes.
AGENT_INSTRUCTIONS_BYTE_BUDGET = 1_000
INSTRUCTION_FILES = (
    "AGENTS.md",
    "CONTRIBUTING.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
)
# What to do when a change pushes a budget over: the count never goes up.
BUDGET_REMEDIES = {
    "ruff-global-ignores": "fix the finding instead of ignoring the rule",
    "ruff-per-file-ignores": "fix the finding instead of ignoring it for the file",
    "type-ignore-comments": "fix the type error instead of adding `# type: ignore`",
    "untyped-functions": (
        "annotate every parameter and the return type of each function this change adds"
    ),
    "broad-exception-handlers": (
        "catch the specific exception instead of `except Exception`"
    ),
}
WINDOWS_PACKAGE_POLICY_TEST = (
    "geno/tests/test_package_manager.py::TestManifestParse::"
    "test_manifest_filesystem_sensitive_dependency_name_raises"
)


@dataclass(frozen=True)
class BudgetResult:
    """Measured debt budget for one CI/DX ratchet."""

    name: str
    actual: int
    budget: int

    @property
    def exceeded(self) -> bool:
        return self.actual > self.budget

    @property
    def stale(self) -> bool:
        """A count fell and the budget did not follow it down."""
        return self.actual < self.budget

    @property
    def passed(self) -> bool:
        return self.actual == self.budget


def _repo_parts(path: Path, root: Path = ROOT) -> tuple[str, ...]:
    try:
        return path.resolve().relative_to(root).parts
    except ValueError:
        return path.parts


def _is_excluded(path: Path, root: Path = ROOT) -> bool:
    parts = _repo_parts(path, root)
    return any(parts[: len(prefix)] == prefix for prefix in EXCLUDED_DEBT_PREFIXES)


def iter_python_debt_files(root: Path = ROOT) -> list[Path]:
    """Return Python files included in non-test CI/DX debt budgets."""
    files: list[Path] = []
    for target in PYTHON_DEBT_TARGETS:
        target_path = root / target
        if not target_path.exists():
            continue
        for path in sorted(target_path.rglob("*.py")):
            if not _is_excluded(path, root):
                files.append(path)
    return files


def count_type_ignores(files: Sequence[Path]) -> int:
    """Count explicit mypy escape hatches in non-test Python code."""
    total = 0
    for path in files:
        source = path.read_text(encoding="utf-8")
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT and token.string.startswith(
                "# type: ignore"
            ):
                total += 1
    return total


def _function_missing_annotations(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    positional_args = [*node.args.posonlyargs, *node.args.args]
    for index, arg in enumerate(positional_args):
        if index == 0 and arg.arg in {"self", "cls"}:
            continue
        if arg.annotation is None:
            return True

    for arg in node.args.kwonlyargs:
        if arg.annotation is None:
            return True
    if node.args.vararg is not None and node.args.vararg.annotation is None:
        return True
    if node.args.kwarg is not None and node.args.kwarg.annotation is None:
        return True
    return node.returns is None


def count_untyped_functions(files: Sequence[Path]) -> int:
    """Count non-test functions missing parameter or return annotations."""
    total = 0
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        total += sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and _function_missing_annotations(node)
        )
    return total


def _is_exception_node(node: ast.AST | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id == "Exception"
    if isinstance(node, ast.Attribute):
        return node.attr == "Exception"
    if isinstance(node, ast.Tuple):
        return any(_is_exception_node(item) for item in node.elts)
    return False


def count_broad_exception_handlers(files: Sequence[Path]) -> int:
    """Count bare and ``Exception`` handlers in non-test Python code."""
    total = 0
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        total += sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.ExceptHandler) and _is_exception_node(node.type)
        )
    return total


def _load_pyproject(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], tomllib.loads(path.read_text(encoding="utf-8")))


def _ruff_lint_table(root: Path = ROOT) -> dict[str, Any]:
    pyproject = _load_pyproject(root / "pyproject.toml")
    return cast(dict[str, Any], pyproject["tool"]["ruff"]["lint"])


def count_ruff_global_ignores(root: Path = ROOT) -> int:
    """Count globally ignored Ruff rules."""
    return len(_ruff_lint_table(root).get("ignore", []))


def count_ruff_per_file_ignores(root: Path = ROOT) -> int:
    """Count per-file Ruff ignore entries across all patterns."""
    ignores = _ruff_lint_table(root).get("per-file-ignores", {})
    return sum(len(rules) for rules in ignores.values())


def check_debt_budgets(root: Path = ROOT) -> list[BudgetResult]:
    """Measure all tracked CI/DX debt budgets."""
    files = iter_python_debt_files(root)
    return [
        BudgetResult(
            "ruff-global-ignores",
            count_ruff_global_ignores(root),
            RUFF_GLOBAL_IGNORE_BUDGET,
        ),
        BudgetResult(
            "ruff-per-file-ignores",
            count_ruff_per_file_ignores(root),
            RUFF_PER_FILE_IGNORE_BUDGET,
        ),
        BudgetResult(
            "type-ignore-comments", count_type_ignores(files), TYPE_IGNORE_BUDGET
        ),
        BudgetResult(
            "untyped-functions",
            count_untyped_functions(files),
            UNTYPED_FUNCTION_BUDGET,
        ),
        BudgetResult(
            "broad-exception-handlers",
            count_broad_exception_handlers(files),
            BROAD_EXCEPTION_HANDLER_BUDGET,
        ),
    ]


def check_local_ci_surface(root: Path = ROOT) -> list[str]:
    """Verify optional and release checks are reachable from local CI."""
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from scripts import local_ci

    errors: list[str] = []
    optional_names = [step.name for step in local_ci.build_optional_steps()]
    if optional_names != ["optional-test-collection", "fuzz-property-tests"]:
        errors.append(
            "local_ci optional mode must expose optional collection and fuzz/property tests"
        )

    full_names = [step.name for step in local_ci.build_full_steps()]
    if "ci-dx-ratchets" not in full_names:
        errors.append("local_ci full mode must include the CI/DX ratchet check")

    release_names = [step.name for step in local_ci.build_release_steps()]
    if "release-gate-vscode" not in release_names:
        errors.append("local_ci release mode must include the VS Code release gate")
    if "release-gate-apps" not in release_names:
        errors.append("local_ci release mode must include the example app release gate")
    return errors


def check_workflow_surface(root: Path = ROOT) -> list[str]:
    """Verify platform and optional-runtime coverage stays represented."""
    ci_workflow = (root / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    release_gate_path = root / ".github" / "workflows" / "release-gate.yml"
    release_gate_workflow = (
        release_gate_path.read_text(encoding="utf-8")
        if release_gate_path.exists()
        else ""
    )
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    required_ci_snippets = {
        "windows-latest": "Windows CI runner",
        "geno/tests/test_cli.py": "Windows CLI/path smoke slice",
        "geno/tests/test_sandbox_config.py": "Windows sandbox config smoke slice",
        WINDOWS_PACKAGE_POLICY_TEST: "Windows package path policy smoke slice",
        "optional-test-collection": "hosted optional collection job",
        "fuzz-property-tests": "hosted fuzz/property job",
        "lsp-tests": "hosted optional LSP job",
        "make security PYTHON=python": "hosted security corpus and bounty job",
        "dependency-audit:": "hosted Python dependency audit job",
        "make dependency-audit PYTHON=python": "hosted dependency audit command",
        'pip install "pip-audit==2.10.0"': "exact pip-audit CI install pin",
    }
    errors = [
        f".github/workflows/ci.yml missing {label}: {snippet}"
        for snippet, label in required_ci_snippets.items()
        if snippet not in ci_workflow
    ]
    if "sandbox-regression" not in makefile:
        errors.append("Makefile missing sandbox-regression local target")
    if "dependency-audit:" not in makefile:
        errors.append("Makefile missing dependency-audit local target")
    required_makefile_snippets = {
        "--require-hashes -r requirements.lock": "runtime lockfile audit",
        "--require-hashes -r requirements-dev.lock": "dev lockfile audit",
        "--strict --progress-spinner off": "strict dependency audit mode",
        "scripts/audit_release_lock.py": "platform-aware release lockfile audit",
        "release-validators:": "non-duplicating hosted release validator target",
    }
    for snippet, label in required_makefile_snippets.items():
        if snippet not in makefile:
            errors.append(f"Makefile missing {label}")

    jobs_text = ci_workflow.split("\njobs:\n", 1)[-1]
    job_matches = re.findall(
        r"(?ms)^  ([A-Za-z0-9_-]+):\s*\n(.*?)(?=^  [A-Za-z0-9_-]+:\s*\n|\Z)",
        jobs_text,
    )
    job_bodies = dict(job_matches)
    for job_name, body in job_bodies.items():
        if "timeout-minutes:" not in body:
            errors.append(f".github/workflows/ci.yml job {job_name} has no timeout")

    setup_python_count = ci_workflow.count("uses: actions/setup-python@")
    pip_cache_count = ci_workflow.count("cache: pip")
    if pip_cache_count != setup_python_count:
        errors.append(
            ".github/workflows/ci.yml must enable pip caching on every "
            f"setup-python step: {pip_cache_count}/{setup_python_count}"
        )

    lsp_job = job_bodies.get("lsp-tests", "")
    if re.search(r"python -m pytest\s+geno/tests/\s", lsp_job):
        errors.append("hosted LSP job must not repeat the full pytest suite")
    for target in (
        "geno/tests/test_lsp.py",
        "geno/tests/test_lsp_cache.py",
        "geno/tests/test_lsp_helpers.py",
        "geno/tests/test_medium_fixes.py",
        "geno/tests/test_project_resolution_consistency.py",
    ):
        if target not in lsp_job:
            errors.append(f"hosted LSP test slice missing {target}")

    compatibility_targets = {
        "compatibility-ubuntu-310": ("ubuntu-latest", "3.10"),
        "compatibility-ubuntu-312": ("ubuntu-latest", "3.12"),
        "compatibility-ubuntu-313": ("ubuntu-latest", "3.13"),
        "compatibility-macos-311": ("macos-latest", "3.11"),
    }
    for job_name, (runner, python_version) in compatibility_targets.items():
        shard_job = job_bodies.get(job_name, "")
        required_shard_snippets = {
            f"name: compatibility-shard ({runner}, {python_version}, "
            "${{ matrix.shard }})": "explicit compatibility shard name",
            "fail-fast: false": "non-fail-fast compatibility strategy",
            "shard: [0, 1]": "two-way compatibility matrix",
            f"runs-on: {runner}": "compatibility runner",
            f"python-version: '{python_version}'": "compatibility Python version",
            "scripts/pytest_shard.py": "deterministic pytest shard runner",
            "--shard-index ${{ matrix.shard }}": "matrix-bound shard selection",
            "--shard-count 2": "two-way shard selection",
            "Run compatibility shard without coverage": "non-coverage pytest step",
        }
        for snippet, label in required_shard_snippets.items():
            if snippet not in shard_job:
                errors.append(f"hosted {job_name} job missing {label}")
        if "--balance-profile" in shard_job:
            errors.append(
                f"hosted {job_name} job must not use the coverage balance profile"
            )
        if "--cov=geno" in shard_job:
            errors.append(f"hosted {job_name} job must not collect coverage")

        report_name = f"{job_name}-report"
        report_job = job_bodies.get(report_name, "")
        required_report_snippets = {
            f"name: test ({runner}, {python_version})": "required compatibility name",
            "if: ${{ always() }}": "failure-propagating aggregate condition",
            f"needs: {job_name}": "compatibility shard dependency",
            f"needs.{job_name}.result": "compatibility shard failure guard",
            "SHARD_RESULT": "explicit compatibility shard result",
            '!= "success"': "fail-closed compatibility result comparison",
            "exit 1": "failing compatibility result exit",
        }
        for snippet, label in required_report_snippets.items():
            if snippet not in report_job:
                errors.append(f"hosted {report_name} job missing {label}")

    if "compatibility-shard (ubuntu-latest, 3.11" in ci_workflow:
        errors.append(
            "canonical Ubuntu/Python 3.11 must not repeat in compatibility CI"
        )

    coverage_shard_job = job_bodies.get("coverage-shard", "")
    for snippet, label in {
        "shard: [0, 1, 2]": "three-way coverage matrix",
        "scripts/pytest_shard.py": "deterministic pytest shard runner",
        "--shard-count 3": "three-way shard selection",
        "--balance-profile coverage-ubuntu-py311": (
            "measured Ubuntu/Python 3.11 coverage balance profile"
        ),
        "--plan-manifest coverage-data/shard-plan.${{ matrix.shard }}.json": (
            "shard plan manifest output"
        ),
        "test -s coverage-data/shard-plan.${{ matrix.shard }}.json": (
            "nonempty shard plan guard"
        ),
        "--timing-manifest coverage-data/shard-timing.${{ matrix.shard }}.json": (
            "shard timing manifest output"
        ),
        "test -s coverage-data/shard-timing.${{ matrix.shard }}.json": (
            "nonempty shard timing guard"
        ),
        "name: coverage-data-${{ matrix.shard }}": (
            "retry-stable coverage artifact producer name"
        ),
        "overwrite: true": "coverage artifact replacement on retry",
        (
            "path: |\n"
            "          coverage-data/coverage.${{ matrix.shard }}\n"
            "          coverage-data/shard-plan.${{ matrix.shard }}.json\n"
            "          coverage-data/shard-timing.${{ matrix.shard }}.json"
        ): "paired coverage, shard plan, and timing artifact upload",
        "retention-days: 14": "timing evidence retention",
        "--cov=geno": "coverage collection",
        "--cov-report=": "deferred aggregate coverage report",
        "COVERAGE_FILE:": "isolated coverage data file",
        "actions/upload-artifact@": "coverage artifact upload",
        "if-no-files-found: error": "missing coverage artifact failure",
    }.items():
        if snippet not in coverage_shard_job:
            errors.append(f"hosted coverage shard job missing {label}")
    if coverage_shard_job.count("actions/upload-artifact@") != 1:
        errors.append("hosted coverage shard job must use one artifact upload action")
    if "--cov-fail-under" in coverage_shard_job:
        errors.append("coverage threshold must run only after shard data is combined")

    coverage_report_job = job_bodies.get("coverage-report", "")
    for snippet, label in {
        "name: test (ubuntu-latest, 3.11)": "canonical required-check name",
        "if: ${{ always() }}": "failure-propagating aggregate condition",
        "needs: coverage-shard": "coverage shard dependency",
        "needs.coverage-shard.result != 'success'": "coverage shard failure guard",
        "actions/download-artifact@": "coverage artifact download",
        "pattern: coverage-data-*": ("retry-stable coverage artifact consumer pattern"),
        "--allow-mixed-attempts": "coverage validation across partial retries",
        "--allow-mixed-images": "coverage validation across hosted image rollouts",
        "path: coverage-data": "coverage artifact download path",
        "merge-multiple: true": "coverage artifact merge",
        "expected 3 shard plans": "complete shard plan artifact guard",
        "find coverage-data -maxdepth 1 -type f -name "
        "'shard-plan.*.json' -print": "exact shard plan artifact glob",
        "--validate-plan-manifests": "shard plan agreement validation",
        "expected 3 shard timings": "complete shard timing artifact guard",
        "find coverage-data -maxdepth 1 -type f -name "
        "'shard-timing.*.json' -print": "exact shard timing artifact glob",
        "--timing-manifests": "shard timing agreement validation",
        "expected 3 coverage shards": "complete shard artifact guard",
        "find coverage-data -maxdepth 1 -type f -name "
        "'coverage.*' -print": "exact coverage artifact glob",
        "python -m coverage combine": "coverage data combination",
        "python -m coverage report --fail-under=80": "aggregate coverage threshold",
        "codecov/codecov-action@": "aggregate Codecov upload",
        "Run type checker on examples": "canonical example checks",
        "Selfhost parity check": "canonical selfhost parity",
        "Selfhost smoke check": "canonical selfhost smoke",
    }.items():
        if snippet not in coverage_report_job:
            errors.append(f"hosted coverage report job missing {label}")

    release_job = job_bodies.get("release-check", "")
    if "make release-validators PYTHON=python" not in release_job:
        errors.append(
            "hosted release check must use the non-duplicating validator slice"
        )
    if "requirements-release.lock" not in release_job:
        errors.append("hosted release check cache must include the release lockfile")

    release_target = ""
    if "\nrelease-validators:\n" in makefile:
        release_target = makefile.split("\nrelease-validators:\n", 1)[-1].split(
            "\nrelease-check:\n", 1
        )[0]
    for snippet, label in {
        "scripts/check_version_alignment.py": "version alignment",
        "scripts/validate_dependencies.py --check-installs": "dependency validation",
        "scripts/release-gate-vscode.sh": "VS Code packaging",
        "scripts/validate_builtin_parity.py": "builtin parity",
        "scripts/validate_spec.py": "spec validation",
        "scripts/run_conformance.py": "language conformance",
        "scripts/validate_supported_targets.py": "target validation",
        "scripts/validate_benchmark.py": "benchmark validation",
    }.items():
        if snippet not in release_target:
            errors.append(f"hosted release validator slice missing {label}")

    for snippet, label in {
        "scripts/release-gate-templates.sh": "template validation",
        "scripts/release_gate_apps.py": "app validation",
        "branches: [main, master]": "main/master branch coverage",
        "timeout-minutes:": "bounded job timeout",
        "cache: pip": "pip caching",
    }.items():
        if snippet not in release_gate_workflow:
            errors.append(f"release-gate workflow missing {label}")

    release_audit_path = root / "scripts" / "audit_release_lock.py"
    release_audit = (
        release_audit_path.read_text(encoding="utf-8")
        if release_audit_path.exists()
        else ""
    )
    for snippet in (
        "--require-hashes",
        "requirements-release.lock",
        'platform.startswith("linux")',
    ):
        if snippet not in release_audit:
            errors.append(
                "scripts/audit_release_lock.py missing Linux release-lock audit "
                f"guard: {snippet}"
            )
    return errors


def check_test_typing_profile_surface(root: Path = ROOT) -> list[str]:
    """Verify tests have a separate staged mypy profile."""
    profile_path = root / "mypy-tests.ini"
    if not profile_path.exists():
        return ["missing staged test typing profile: mypy-tests.ini"]

    profile_text = profile_path.read_text(encoding="utf-8")
    errors: list[str] = []
    required_snippets = {
        "files = geno/tests": "test file scope",
        "check_untyped_defs = True": "test function body checking",
        "follow_imports = skip": "test-friendly import boundary",
    }
    for snippet, label in required_snippets.items():
        if snippet not in profile_text:
            errors.append(f"mypy-tests.ini missing {label}: {snippet}")

    pyproject = _load_pyproject(root / "pyproject.toml")
    mypy_config = cast(dict[str, Any], pyproject["tool"]["mypy"])
    excludes = mypy_config.get("exclude", [])
    if "^geno/tests/" not in excludes:
        errors.append("production mypy profile must keep tests excluded")
    return errors


def check_production_typing_profile(root: Path = ROOT) -> list[str]:
    """Verify the production mypy profile is not relaxed to make code pass.

    Relaxations for tests belong in ``mypy-tests.ini``.
    """
    pyproject = _load_pyproject(root / "pyproject.toml")
    mypy_config = cast(dict[str, Any], pyproject["tool"]["mypy"])
    errors: list[str] = []

    for flag in PRODUCTION_MYPY_REQUIRED_FLAGS:
        if mypy_config.get(flag) is not True:
            errors.append(f"production mypy profile must keep {flag} = true")

    allowed_keys = {
        "python_version",
        "exclude",
        "overrides",
        *PRODUCTION_MYPY_REQUIRED_FLAGS,
    }
    for key in sorted(set(mypy_config) - allowed_keys):
        errors.append(
            f"production mypy profile gained {key}: relax test typing in "
            "mypy-tests.ini, or allow the key in scripts/check_ci_dx_ratchets.py"
        )

    excludes = mypy_config.get("exclude", [])
    for pattern in excludes:
        if pattern != "^geno/tests/":
            errors.append(f"production mypy profile must not exclude {pattern}")

    for override in mypy_config.get("overrides", []):
        modules = override.get("module", [])
        modules = [modules] if isinstance(modules, str) else list(modules)
        for module in modules:
            if module not in PRODUCTION_MYPY_OVERRIDE_MODULES:
                errors.append(
                    f"production mypy profile has an override for {module}: "
                    "only optional third-party imports may be overridden"
                )
        for key in sorted(set(override) - {"module", "ignore_missing_imports"}):
            errors.append(f"production mypy override must not set {key}")
    return errors


def check_contribution_policy_surface(root: Path = ROOT) -> list[str]:
    """Verify commit and pull request conventions are checked, not described."""
    errors: list[str] = []

    workflow_path = root / ".github" / "workflows" / "pr-metadata.yml"
    workflow = (
        workflow_path.read_text(encoding="utf-8") if workflow_path.exists() else ""
    )
    for snippet, label in {
        "scripts/check_pr_metadata.py": "metadata check command",
        "types: [opened, edited, reopened, synchronize]": (
            "re-check when the title or description is edited"
        ),
        "PR_TITLE: ${{ github.event.pull_request.title }}": "title via environment",
        "PR_BODY: ${{ github.event.pull_request.body }}": "body via environment",
        "timeout-minutes:": "bounded job timeout",
    }.items():
        if snippet not in workflow:
            errors.append(f"pr-metadata workflow missing {label}")
    if re.search(r"run:.*\$\{\{\s*github\.event\.pull_request", workflow):
        errors.append(
            "pr-metadata workflow must not interpolate pull request fields "
            "into a shell command"
        )

    hooks_path = root / ".pre-commit-config.yaml"
    hooks = hooks_path.read_text(encoding="utf-8") if hooks_path.exists() else ""
    if "scripts/check_pr_metadata.py --commit-msg-file" not in hooks:
        errors.append("pre-commit config missing the commit subject hook")
    if "stages: [commit-msg]" not in hooks:
        errors.append("commit subject hook must run at the commit-msg stage")
    return errors


def _documented_code_spans(text: str) -> list[str]:
    spans = re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.S)
    spans += re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    return spans


def _documented_repo_paths(spans: list[str], root: Path) -> list[str]:
    """Return repo paths named in backticks or fenced blocks."""
    top_level = {child.name for child in root.iterdir()}
    paths: list[str] = []
    for span in spans:
        for token in span.split():
            token = token.strip("\"'(),;:").split("::", 1)[0]
            if not token or any(char in token for char in "<>*$[]{}=|"):
                continue
            first = token.split("/", 1)[0]
            looks_like_path = token.endswith("/") or re.search(
                r"\.[A-Za-z0-9]+$", token
            )
            if (
                "/" in token
                and first in top_level
                and looks_like_path
                and token not in paths
            ):
                paths.append(token)
    return paths


def _documented_make_targets(spans: list[str]) -> list[str]:
    command = r"(?:^|&&|\|\||;)[ \t]*(?:\$[ \t]+)?make[ \t]+([a-z][a-z0-9-]*)"
    return sorted({name for span in spans for name in re.findall(command, span, re.M)})


def _documented_local_ci_modes(text: str) -> list[str]:
    return sorted(set(re.findall(r"scripts/local_ci\.py ([a-z][a-z-]*)", text)))


def check_agent_text_surface(root: Path = ROOT) -> list[str]:
    """Keep contributor instructions short and their references live.

    ``AGENTS.md`` is loaded into every agent session, so it has a byte budget:
    a rule that can be checked belongs in a script or test, not in that file.
    Every path, make target, and local CI mode the instruction files name must
    exist.
    """
    errors: list[str] = []

    agents_path = root / "AGENTS.md"
    if agents_path.exists():
        size = len(agents_path.read_bytes())
        if size > AGENT_INSTRUCTIONS_BYTE_BUDGET:
            errors.append(
                f"AGENTS.md is {size} bytes, over its "
                f"{AGENT_INSTRUCTIONS_BYTE_BUDGET}-byte budget: make the new rule "
                "a check under scripts/ or geno/tests/ instead of prose"
            )

    makefile_path = root / "Makefile"
    makefile = (
        makefile_path.read_text(encoding="utf-8") if makefile_path.exists() else ""
    )
    make_targets = set(re.findall(r"^([A-Za-z0-9_-]+):", makefile, flags=re.M))

    local_ci_modes: set[str] = set()
    if (root / "scripts" / "local_ci.py").exists():
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from scripts import local_ci

        local_ci_modes = set(local_ci.MODES)

    for relative in INSTRUCTION_FILES:
        path = root / relative
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        spans = _documented_code_spans(text)
        for documented in _documented_repo_paths(spans, root):
            if not (root / documented).exists():
                errors.append(
                    f"{relative} names a path that does not exist: {documented}"
                )
        for target in _documented_make_targets(spans):
            if target not in make_targets:
                errors.append(
                    f"{relative} names a make target that does not exist: {target}"
                )
        for mode in _documented_local_ci_modes(text):
            if local_ci_modes and mode not in local_ci_modes:
                errors.append(
                    f"{relative} names a local CI mode that does not exist: {mode}"
                )
    return errors


def collect_errors(root: Path = ROOT) -> list[str]:
    """Collect all ratchet and CI surface failures."""
    errors: list[str] = []
    for result in check_debt_budgets(root):
        if result.exceeded:
            errors.append(
                f"{result.name} budget exceeded: {result.actual} > {result.budget}: "
                f"{BUDGET_REMEDIES[result.name]}"
            )
        elif result.stale:
            errors.append(
                f"{result.name} budget is stale: lower it to {result.actual} "
                f"(currently {result.budget})"
            )
    errors.extend(check_local_ci_surface(root))
    errors.extend(check_workflow_surface(root))
    errors.extend(check_test_typing_profile_surface(root))
    errors.extend(check_production_typing_profile(root))
    errors.extend(check_contribution_policy_surface(root))
    errors.extend(check_agent_text_surface(root))
    return errors


def main() -> int:
    """CLI entrypoint."""
    results = check_debt_budgets(ROOT)
    print("CI/DX ratchet budgets:")
    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"  [{status}] {result.name}: {result.actual}/{result.budget}")

    errors = collect_errors(ROOT)
    if errors:
        print("\nCI/DX ratchet errors:")
        for error in errors:
            print(f"  [FAIL] {error}")
        return 1

    print("\nCI/DX ratchet check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
