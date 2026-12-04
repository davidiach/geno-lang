"""Tests for scripts/check_ci_dx_ratchets.py."""

import re
from pathlib import Path

from scripts import check_ci_dx_ratchets as ratchets


def test_current_repo_ci_dx_ratchets_pass() -> None:
    assert ratchets.collect_errors() == []


def test_broad_exception_count_includes_bare_and_exception_handlers(
    tmp_path: Path,
) -> None:
    source = tmp_path / "demo.py"
    source.write_text(
        """
def demo(kind):
    try:
        return kind()
    except ValueError:
        return "typed"
    except Exception:
        return "broad"

def bare():
    try:
        return 1
    except:
        return 2
""",
        encoding="utf-8",
    )

    assert ratchets.count_broad_exception_handlers([source]) == 2


def test_debt_budget_measurements_are_reported(tmp_path: Path) -> None:
    (tmp_path / "geno").mkdir()
    (tmp_path / "benchmark").mkdir()
    (tmp_path / "experiment").mkdir()
    (tmp_path / "analysis").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "geno" / "module.py").write_text(
        """
value = 1  # type: ignore[assignment]

def typed(value: int) -> int:
    return value + 1

def missing(value):
    return value

try:
    value += 1
except Exception:
    value = 0
""",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.ruff.lint]
ignore = ["E501", "F401"]

[tool.ruff.lint.per-file-ignores]
"geno/tests/*" = ["S", "PT"]
""",
        encoding="utf-8",
    )

    results = {result.name: result for result in ratchets.check_debt_budgets(tmp_path)}

    assert results["ruff-global-ignores"].actual == 2
    assert results["ruff-per-file-ignores"].actual == 2
    assert results["type-ignore-comments"].actual == 1
    assert results["untyped-functions"].actual == 1
    assert results["broad-exception-handlers"].actual == 1


def test_workflow_surface_reports_missing_required_snippet(tmp_path: Path) -> None:
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    (workflow_dir / "ci.yml").write_text("jobs:\n  smoke: windows-latest\n")
    (tmp_path / "Makefile").write_text("all:\n\t@true\n")

    errors = ratchets.check_workflow_surface(tmp_path)

    assert any("Windows sandbox config smoke slice" in error for error in errors)
    assert any("sandbox-regression" in error for error in errors)
    assert any("hosted security corpus and bounty job" in error for error in errors)
    assert any("hosted Python dependency audit job" in error for error in errors)
    assert any("dependency-audit local target" in error for error in errors)
    assert any("release lockfile audit" in error for error in errors)
    assert any("Linux release-lock audit guard" in error for error in errors)
    assert any("exact pip-audit CI install pin" in error for error in errors)


def test_workflow_surface_reports_efficiency_regressions(tmp_path: Path) -> None:
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    (workflow_dir / "ci.yml").write_text(
        """jobs:
  lsp-tests:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@example
      - run: python -m pytest geno/tests/ -q
  test:
    runs-on: ubuntu-latest
    steps:
      - run: python -m pytest geno/tests/ --cov=geno
  release-check:
    runs-on: ubuntu-latest
    steps:
      - run: make release-check
""",
        encoding="utf-8",
    )
    (tmp_path / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")

    errors = ratchets.check_workflow_surface(tmp_path)

    assert any("has no timeout" in error for error in errors)
    assert any("pip caching" in error for error in errors)
    assert any("LSP job must not repeat" in error for error in errors)
    assert any("coverage shard job missing" in error for error in errors)
    assert any("coverage report job missing" in error for error in errors)
    assert any("non-duplicating validator slice" in error for error in errors)
    assert any("cache must include the release lockfile" in error for error in errors)
    assert any("release validator slice missing" in error for error in errors)
    assert any("release-gate workflow missing" in error for error in errors)
    assert any("main/master branch coverage" in error for error in errors)


def test_workflow_surface_reports_compatibility_shard_regressions(
    tmp_path: Path,
) -> None:
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    workflow = (ratchets.ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    workflow = workflow.replace("        shard: [0, 1]", "        shard: [0]", 1)
    workflow = workflow.replace(
        "          --shard-index ${{ matrix.shard }} \\\n          --shard-count 2",
        "          --shard-index 0 \\\n          --shard-count 2",
        1,
    )
    workflow = workflow.replace(
        "          --shard-count 2 \\\n",
        "          --shard-count 2 \\\n"
        "          --balance-profile coverage-ubuntu-py311 \\\n",
        1,
    )
    workflow = workflow.replace(
        "    needs: compatibility-ubuntu-312",
        "    needs: compatibility-ubuntu-310",
        1,
    )
    (workflow_dir / "ci.yml").write_text(workflow, encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        (ratchets.ROOT / "Makefile").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    errors = ratchets.check_workflow_surface(tmp_path)

    assert (
        "hosted compatibility-ubuntu-310 job missing two-way compatibility matrix"
        in errors
    )
    assert (
        "hosted compatibility-ubuntu-310 job missing matrix-bound shard selection"
        in errors
    )
    assert (
        "hosted compatibility-ubuntu-312-report job missing compatibility shard dependency"
        in errors
    )
    assert (
        "hosted compatibility-ubuntu-310 job must not use the coverage balance profile"
        in errors
    )


def test_workflow_surface_reports_coverage_balance_profile_regression(
    tmp_path: Path,
) -> None:
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    workflow = (ratchets.ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    workflow = workflow.replace(
        "          --balance-profile coverage-ubuntu-py311 \\\n", "", 1
    )
    (workflow_dir / "ci.yml").write_text(workflow, encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        (ratchets.ROOT / "Makefile").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    errors = ratchets.check_workflow_surface(tmp_path)

    assert (
        "hosted coverage shard job missing measured Ubuntu/Python 3.11 coverage "
        "balance profile" in errors
    )


def test_workflow_surface_reports_shard_plan_regressions(tmp_path: Path) -> None:
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    workflow = (ratchets.ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    workflow = workflow.replace(
        "          --plan-manifest coverage-data/shard-plan.${{ matrix.shard }}.json "
        "\\\n",
        "",
        1,
    )
    workflow = workflow.replace(
        "        test -s coverage-data/shard-plan.${{ matrix.shard }}.json\n",
        "",
        1,
    )
    workflow = workflow.replace(
        "          coverage-data/shard-plan.${{ matrix.shard }}.json\n",
        "",
        1,
    )
    workflow = workflow.replace(
        '          --validate-plan-manifests "${plan_files[@]}" \\\n',
        "",
        1,
    )
    (workflow_dir / "ci.yml").write_text(workflow, encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        (ratchets.ROOT / "Makefile").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    errors = ratchets.check_workflow_surface(tmp_path)

    assert "hosted coverage shard job missing shard plan manifest output" in errors
    assert "hosted coverage shard job missing nonempty shard plan guard" in errors
    assert (
        "hosted coverage shard job missing paired coverage, shard plan, and timing "
        "artifact upload" in errors
    )
    assert (
        "hosted coverage report job missing shard plan agreement validation" in errors
    )


def test_workflow_surface_reports_shard_timing_regressions(
    tmp_path: Path,
) -> None:
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    workflow = (ratchets.ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    workflow = workflow.replace(
        "          --timing-manifest coverage-data/shard-timing.${{ matrix.shard }}.json "
        "\\\n",
        "",
        1,
    )
    workflow = workflow.replace(
        "        test -s coverage-data/shard-timing.${{ matrix.shard }}.json\n",
        "",
        1,
    )
    workflow = workflow.replace(
        "          coverage-data/shard-timing.${{ matrix.shard }}.json\n",
        "",
        1,
    )
    workflow = workflow.replace("        retention-days: 14\n", "", 1)
    workflow = workflow.replace("        overwrite: true\n", "", 1)
    workflow = workflow.replace("          --allow-mixed-attempts \\\n", "", 1)
    workflow = workflow.replace("          --allow-mixed-images \\\n", "", 1)
    workflow = workflow.replace(
        '          --timing-manifests "${timing_files[@]}"\n',
        "",
        1,
    )
    workflow = workflow.replace(
        "        name: coverage-data-${{ matrix.shard }}\n",
        "        name: mistyped-coverage-${{ matrix.shard }}\n",
        1,
    )
    workflow = workflow.replace(
        "        pattern: coverage-data-*\n",
        "        pattern: mistyped-coverage-*\n",
        1,
    )
    workflow = workflow.replace(
        "        path: coverage-data\n",
        "        path: mistyped-coverage\n",
        1,
    )
    workflow = workflow.replace(
        "find coverage-data -maxdepth 1 -type f -name 'shard-timing.*.json' -print",
        "find coverage-data -maxdepth 1 -type f -name 'mistyped-timing.*.json' -print",
        1,
    )
    workflow = workflow.replace(
        "find coverage-data -maxdepth 1 -type f -name 'shard-plan.*.json' -print",
        "find coverage-data -maxdepth 1 -type f -name 'mistyped-plan.*.json' -print",
        1,
    )
    workflow = workflow.replace(
        "find coverage-data -maxdepth 1 -type f -name 'coverage.*' -print",
        "find coverage-data -maxdepth 1 -type f -name 'mistyped-coverage.*' -print",
        1,
    )
    # Read the pinned upload step from ci.yml so action bumps don't defeat the
    # duplication below.
    upload_action = re.search(
        r"^      uses: actions/upload-artifact@.*\n", workflow, re.MULTILINE
    )
    assert upload_action is not None
    workflow = workflow.replace(upload_action[0], upload_action[0] * 2, 1)
    (workflow_dir / "ci.yml").write_text(workflow, encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        (ratchets.ROOT / "Makefile").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    errors = ratchets.check_workflow_surface(tmp_path)

    assert "hosted coverage shard job missing shard timing manifest output" in errors
    assert "hosted coverage shard job missing nonempty shard timing guard" in errors
    assert (
        "hosted coverage shard job missing paired coverage, shard plan, and timing "
        "artifact upload" in errors
    )
    assert "hosted coverage shard job missing timing evidence retention" in errors
    assert (
        "hosted coverage shard job missing coverage artifact replacement on retry"
        in errors
    )
    assert (
        "hosted coverage report job missing coverage validation across partial retries"
        in errors
    )
    assert (
        "hosted coverage report job missing coverage validation across hosted image "
        "rollouts" in errors
    )
    assert (
        "hosted coverage shard job missing retry-stable coverage artifact "
        "producer name" in errors
    )
    assert "hosted coverage shard job must use one artifact upload action" in errors
    assert (
        "hosted coverage report job missing retry-stable coverage artifact "
        "consumer pattern" in errors
    )
    assert (
        "hosted coverage report job missing coverage artifact download path" in errors
    )
    assert "hosted coverage report job missing exact shard plan artifact glob" in errors
    assert (
        "hosted coverage report job missing exact shard timing artifact glob" in errors
    )
    assert "hosted coverage report job missing exact coverage artifact glob" in errors
    assert (
        "hosted coverage report job missing shard timing agreement validation" in errors
    )


def test_test_typing_profile_surface_reports_missing_profile(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.mypy]
exclude = ["^geno/tests/"]
""",
        encoding="utf-8",
    )

    errors = ratchets.check_test_typing_profile_surface(tmp_path)

    assert errors == ["missing staged test typing profile: mypy-tests.ini"]


def test_stale_budget_is_an_error(monkeypatch) -> None:
    monkeypatch.setattr(ratchets, "TYPE_IGNORE_BUDGET", ratchets.TYPE_IGNORE_BUDGET + 1)

    errors = ratchets.collect_errors()

    assert errors == [
        "type-ignore-comments budget is stale: lower it to "
        f"{ratchets.TYPE_IGNORE_BUDGET - 1} (currently {ratchets.TYPE_IGNORE_BUDGET})"
    ]


def test_exceeded_budget_is_an_error(monkeypatch) -> None:
    monkeypatch.setattr(ratchets, "TYPE_IGNORE_BUDGET", ratchets.TYPE_IGNORE_BUDGET - 1)

    errors = ratchets.collect_errors()

    assert errors == [
        "type-ignore-comments budget exceeded: "
        f"{ratchets.TYPE_IGNORE_BUDGET + 1} > {ratchets.TYPE_IGNORE_BUDGET}: "
        "fix the type error instead of adding `# type: ignore`"
    ]


def test_every_budget_names_its_remedy() -> None:
    names = {result.name for result in ratchets.check_debt_budgets()}

    assert set(ratchets.BUDGET_REMEDIES) == names


def _write_mypy_profile(tmp_path: Path, body: str) -> None:
    (tmp_path / "pyproject.toml").write_text(body, encoding="utf-8")


def test_production_typing_profile_accepts_the_current_shape(tmp_path: Path) -> None:
    _write_mypy_profile(
        tmp_path,
        """
[tool.mypy]
python_version = "3.10"
warn_return_any = true
warn_unused_configs = true
check_untyped_defs = true
exclude = ["^geno/tests/"]

[[tool.mypy.overrides]]
module = ["tomli", "pygls.*"]
ignore_missing_imports = true
""",
    )

    assert ratchets.check_production_typing_profile(tmp_path) == []


def test_production_typing_profile_rejects_relaxations(tmp_path: Path) -> None:
    _write_mypy_profile(
        tmp_path,
        """
[tool.mypy]
warn_return_any = false
warn_unused_configs = true
ignore_errors = true
exclude = ["^geno/tests/", "^geno/sandbox\\\\.py$"]

[[tool.mypy.overrides]]
module = "geno.interpreter"
disallow_untyped_defs = false
""",
    )

    assert ratchets.check_production_typing_profile(tmp_path) == [
        "production mypy profile must keep warn_return_any = true",
        "production mypy profile must keep check_untyped_defs = true",
        "production mypy profile gained ignore_errors: relax test typing in "
        "mypy-tests.ini, or allow the key in scripts/check_ci_dx_ratchets.py",
        "production mypy profile must not exclude ^geno/sandbox\\.py$",
        "production mypy profile has an override for geno.interpreter: "
        "only optional third-party imports may be overridden",
        "production mypy override must not set disallow_untyped_defs",
    ]


def test_contribution_policy_surface_reports_missing_checks(tmp_path: Path) -> None:
    errors = ratchets.check_contribution_policy_surface(tmp_path)

    assert "pr-metadata workflow missing metadata check command" in errors
    assert "pre-commit config missing the commit subject hook" in errors


def test_contribution_policy_surface_rejects_shell_interpolation(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "pr-metadata.yml").write_text(
        "run: python3 scripts/check_pr_metadata.py --title "
        '"${{ github.event.pull_request.title }}"\n',
        encoding="utf-8",
    )

    errors = ratchets.check_contribution_policy_surface(tmp_path)

    assert (
        "pr-metadata workflow must not interpolate pull request fields "
        "into a shell command" in errors
    )


def test_agent_text_surface_enforces_the_byte_budget(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        "x" * (ratchets.AGENT_INSTRUCTIONS_BYTE_BUDGET + 1), encoding="utf-8"
    )

    errors = ratchets.check_agent_text_surface(tmp_path)

    assert len(errors) == 1
    assert "over its" in errors[0]
    assert "instead of prose" in errors[0]


def test_agent_text_surface_reports_dead_references(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "real.py").write_text("", encoding="utf-8")
    (tmp_path / "Makefile").write_text("lint:\n\ttrue\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "Run `python3 scripts/real.py` then `scripts/gone.py`.\n\n"
        "```bash\nmake lint\nmake vanished\npython3 scripts/real.py <paths...>\n```\n",
        encoding="utf-8",
    )

    assert ratchets.check_agent_text_surface(tmp_path) == [
        "AGENTS.md names a path that does not exist: scripts/gone.py",
        "AGENTS.md names a make target that does not exist: vanished",
    ]


def test_agent_text_checks_make_commands_but_ignores_prose(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("lint:\n\ttrue\n", encoding="utf-8")
    (tmp_path / "CONTRIBUTING.md").write_text(
        "Please make sure the tests pass before you make a pull request.\n"
        "Run `make lint` and `make missing-inline`.\n\n"
        "```bash\n# make sure lint passes\nmake lint && make missing-fenced\n```\n",
        encoding="utf-8",
    )

    assert ratchets.check_agent_text_surface(tmp_path) == [
        "CONTRIBUTING.md names a make target that does not exist: missing-fenced",
        "CONTRIBUTING.md names a make target that does not exist: missing-inline",
    ]


def test_agent_text_surface_reports_unknown_local_ci_mode(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "local_ci.py").write_text("", encoding="utf-8")
    (tmp_path / "CONTRIBUTING.md").write_text(
        "Run `python3 scripts/local_ci.py everything`.\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(ratchets.ROOT))

    assert ratchets.check_agent_text_surface(tmp_path) == [
        "CONTRIBUTING.md names a local CI mode that does not exist: everything"
    ]
