"""Tests for the local CI workflow helper."""

import os
import subprocess
import sys

import pytest

import scripts.local_ci as local_ci
from scripts.local_ci import (
    Step,
    build_full_steps,
    build_optional_steps,
    build_release_steps,
    build_targeted_steps,
    main,
    run_steps,
)


class TestBuildTargetedSteps:
    def test_python_changes_include_lint_type_compile_and_pytest(self, tmp_path):
        source_file = tmp_path / "demo.py"
        source_file.write_text("print('demo')\n")
        test_file = tmp_path / "test_demo.py"
        test_file.write_text("def test_demo():\n    assert True\n")

        steps = build_targeted_steps(
            [str(source_file)],
            [str(test_file)],
        )

        names = [step.name for step in steps]
        assert names == [
            "ruff-check-targeted",
            "ruff-format-targeted",
            "mypy-targeted",
            "compileall-targeted",
            "pytest-targeted",
        ]
        mypy_step = next(step for step in steps if step.name == "mypy-targeted")
        assert mypy_step.soft_fail_issue is None

    def test_geno_source_changes_include_security_check(self):
        steps = build_targeted_steps(["geno/lsp_server.py"], [])

        assert "ruff-security-targeted" in [step.name for step in steps]

    def test_non_python_paths_require_explicit_tests(self, tmp_path):
        note_file = tmp_path / "notes.md"
        note_file.write_text("# Notes\n")

        with pytest.raises(ValueError, match="No runnable local CI steps"):
            build_targeted_steps([str(note_file)], [])

    def test_pytest_only_targeted_run_is_allowed(self, tmp_path):
        test_file = tmp_path / "test_demo.py"
        test_file.write_text("def test_demo():\n    assert True\n")

        steps = build_targeted_steps([], [str(test_file)])

        assert [step.name for step in steps] == ["pytest-targeted"]

    def test_pytest_node_ids_are_preserved(self, tmp_path):
        test_file = tmp_path / "test_demo.py"
        test_file.write_text("def test_demo():\n    assert True\n")

        steps = build_targeted_steps([], [f"{test_file}::test_demo"])

        assert steps[0].command == (
            sys.executable,
            "-m",
            "pytest",
            "-q",
            f"{test_file}::test_demo",
        )


class TestBuildFullSteps:
    def test_full_plan_treats_repo_wide_mypy_as_required(self):
        steps = build_full_steps()

        mypy_step = next(step for step in steps if step.name == "mypy-full")
        assert mypy_step.soft_fail_issue is None

    def test_full_plan_includes_anytype_recovery_ratchet(self):
        steps = {step.name: step for step in build_full_steps()}

        assert steps["anytype-recovery-ratchet"].command == (
            sys.executable,
            "scripts/check_anytype_recovery.py",
        )

    def test_full_plan_includes_ci_dx_ratchets(self):
        steps = {step.name: step for step in build_full_steps()}

        assert steps["ci-dx-ratchets"].command == (
            sys.executable,
            "scripts/check_ci_dx_ratchets.py",
        )

    def test_full_and_release_plans_do_not_include_optional_jobs(self):
        full_names = [step.name for step in build_full_steps()]
        release_names = [step.name for step in build_release_steps()]

        assert "optional-test-collection" not in full_names
        assert "fuzz-property-tests" not in full_names
        assert "optional-test-collection" not in release_names
        assert "fuzz-property-tests" not in release_names

    def test_release_plan_extends_full_plan(self):
        full_names = [step.name for step in build_full_steps()]
        release_names = [step.name for step in build_release_steps()]

        for name in full_names:
            assert name in release_names
        assert "version-alignment" in release_names
        assert "validate-spec" in release_names
        assert "language-conformance" in release_names
        assert "validate-supported-targets" in release_names
        assert "selfhost-parity" in release_names
        assert "validate-benchmark" in release_names
        assert "release-gate-templates" in release_names
        assert "release-gate-vscode" in release_names
        assert "release-gate-apps" in release_names

    def test_release_plan_includes_release_check_parity_commands(self):
        steps = {step.name: step for step in build_release_steps()}

        assert steps["release-gate-templates"].env == {"PYTHON": sys.executable}
        assert steps["release-gate-vscode"].env == {"PYTHON": sys.executable}
        assert steps["release-gate-apps"].command == (
            sys.executable,
            "scripts/release_gate_apps.py",
        )
        assert steps["validate-spec"].command == (
            sys.executable,
            "scripts/validate_spec.py",
        )
        assert steps["language-conformance"].command == (
            sys.executable,
            "scripts/run_conformance.py",
            "--all-retained",
            "--target",
            "all",
            "--require-node",
        )
        assert steps["validate-supported-targets"].command == (
            sys.executable,
            "scripts/validate_supported_targets.py",
        )
        assert steps["selfhost-parity"].command == (
            sys.executable,
            "scripts/check_selfhost_parity.py",
        )
        assert steps["ci-dx-ratchets"].command == (
            sys.executable,
            "scripts/check_ci_dx_ratchets.py",
        )

    def test_release_plan_follows_release_check_order(self):
        release_names = [step.name for step in build_release_steps()]

        assert release_names == [
            "version-alignment",
            "dependency-lock-gate",
            "release-gate-templates",
            "release-gate-vscode",
            "release-gate-apps",
            "builtin-parity",
            "validate-spec",
            "language-conformance",
            "validate-supported-targets",
            "ruff-check-full",
            "ruff-format-full",
            "mypy-full",
            "anytype-recovery-ratchet",
            "ci-dx-ratchets",
            "ruff-security-full",
            "pytest-full",
            "examples-check",
            "selfhost-parity",
            "validate-benchmark",
        ]


class TestBuildOptionalSteps:
    def test_optional_plan_matches_hosted_optional_jobs(self):
        steps = build_optional_steps()

        assert [step.name for step in steps] == [
            "optional-test-collection",
            "fuzz-property-tests",
        ]
        assert steps[0].command == (
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "geno/tests/test_backend_parity.py",
            "geno/tests/test_fuzzing.py",
            "geno/tests/test_property_based.py",
            "geno/tests/test_differential_fuzzing.py",
            "-q",
        )
        assert steps[1].command == (
            sys.executable,
            "-m",
            "pytest",
            "geno/tests/test_property_based.py",
            "geno/tests/test_fuzzing.py",
            "geno/tests/test_differential_fuzzing.py",
            "-q",
            "--tb=short",
            "--timeout=60",
        )


class TestCliParsing:
    def test_dry_run_is_accepted_after_subcommand(self):
        assert main(["full", "--dry-run"]) == 0

    def test_optional_dry_run_routes_to_optional_plan(self, monkeypatch):
        captured: dict[str, object] = {}

        def fake_run_steps(steps, dry_run=False, keep_going=False):
            captured["names"] = [step.name for step in steps]
            captured["dry_run"] = dry_run
            captured["keep_going"] = keep_going
            return 0

        monkeypatch.setattr(local_ci, "run_steps", fake_run_steps)

        assert main(["optional", "--dry-run"]) == 0
        assert captured == {
            "names": ["optional-test-collection", "fuzz-property-tests"],
            "dry_run": True,
            "keep_going": False,
        }

    def test_global_dry_run_routes_to_optional_plan(self, monkeypatch):
        captured: dict[str, object] = {}

        def fake_run_steps(steps, dry_run=False, keep_going=False):
            captured["names"] = [step.name for step in steps]
            captured["dry_run"] = dry_run
            captured["keep_going"] = keep_going
            return 0

        monkeypatch.setattr(local_ci, "run_steps", fake_run_steps)

        assert main(["--dry-run", "optional"]) == 0
        assert captured == {
            "names": ["optional-test-collection", "fuzz-property-tests"],
            "dry_run": True,
            "keep_going": False,
        }

    def test_keep_going_is_forwarded_after_subcommand(self, monkeypatch):
        captured: dict[str, object] = {}

        def fake_run_steps(steps, dry_run=False, keep_going=False):
            captured["keep_going"] = keep_going
            return 0

        monkeypatch.setattr(local_ci, "run_steps", fake_run_steps)

        assert main(["full", "--keep-going"]) == 0
        assert captured == {"keep_going": True}


class TestRunSteps:
    def test_stops_after_first_hard_failure_by_default(self):
        executed: list[str] = []

        def fail() -> int:
            executed.append("fail")
            return 1

        def later() -> int:
            executed.append("later")
            return 0

        exit_code = run_steps([Step("fail", runner=fail), Step("later", runner=later)])

        assert exit_code == 1
        assert executed == ["fail"]

    def test_keep_going_runs_steps_after_a_hard_failure(self):
        executed: list[str] = []

        def fail() -> int:
            executed.append("fail")
            return 1

        def later() -> int:
            executed.append("later")
            return 0

        exit_code = run_steps(
            [Step("fail", runner=fail), Step("later", runner=later)],
            keep_going=True,
        )

        assert exit_code == 1
        assert executed == ["fail", "later"]


def _repo_files() -> list[str]:
    """Tracked files only: untracked build output is not part of the repo."""
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=local_ci.REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        pytest.skip("no git index available")
    return [os.fsdecode(path) for path in result.stdout.split(b"\0") if path]


class TestSubsystemTable:
    def test_every_file_belongs_to_a_subsystem(self):
        unmapped = [
            path
            for path in _repo_files()
            if not local_ci.subsystems_for(path) and not local_ci.is_unvalidated(path)
        ]

        assert unmapped == [], (
            "add these paths to SUBSYSTEMS (or UNVALIDATED_PATTERNS) in "
            "scripts/local_ci.py so `local_ci.py changed` knows how to validate them"
        )

    def test_every_pattern_matches_a_file(self):
        tracked = _repo_files()
        dead = [
            (subsystem.name, pattern)
            for subsystem in local_ci.SUBSYSTEMS
            for pattern in subsystem.patterns
            if not any(local_ci._matches(path, (pattern,)) for path in tracked)
        ]

        assert dead == []

    def test_every_listed_test_and_check_exists(self):
        for subsystem in local_ci.SUBSYSTEMS:
            for target in subsystem.tests:
                assert (local_ci.REPO_ROOT / target).is_file(), target
            for check in subsystem.checks:
                script = local_ci.CHECK_COMMANDS[check][1]
                assert (local_ci.REPO_ROOT / script).is_file(), script

    def test_subsystem_names_are_unique(self):
        names = [subsystem.name for subsystem in local_ci.SUBSYSTEMS]

        assert len(names) == len(set(names))

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("geno/parser_expressions.py", ["frontend"]),
            ("geno/js_compiler.py", ["backends"]),
            ("geno/builtin_manifest.py", ["builtins"]),
            ("geno/sandbox.py", ["security"]),
            ("geno/tests/security_corpus/env_leak.geno", ["security"]),
            ("geno/std/List.geno", ["stdlib"]),
            ("docs/spec/v0.7.md", ["docs"]),
            ("geno/tests/test_parser.py", ["tests"]),
            ("geno/cli/run.py", ["tooling"]),
        ],
    )
    def test_representative_paths(self, path, expected):
        assert [s.name for s in local_ci.subsystems_for(path)] == expected


class TestBuildChangedSteps:
    def test_builtin_change_selects_lint_tests_and_validators(self):
        steps = local_ci.build_changed_steps(["geno/builtin_manifest.py"])
        by_name = {step.name: step for step in steps}

        assert list(by_name) == [
            "ruff-check-changed",
            "ruff-format-changed",
            "mypy-changed",
            "compileall-changed",
            "ruff-security-changed",
            "pytest-changed",
            "prelude-bindings",
            "builtin-parity",
            "validate-spec",
            "validate-supported-targets",
            "ci-dx-ratchets",
            "tests-accompany-change",
        ]
        pytest_command = by_name["pytest-changed"].command
        assert "geno/tests/test_builtin_metadata.py" in pytest_command
        assert "geno/tests/test_builtin_fail_closed.py" in pytest_command

    def test_subsystems_are_unioned_without_repeating_tests(self):
        steps = local_ci.build_changed_steps(
            ["geno/builtins.py", "geno/_runtime_support.py"]
        )
        pytest_command = next(s for s in steps if s.name == "pytest-changed").command

        assert pytest_command.count("geno/tests/test_builtin_fail_closed.py") == 1
        assert "geno/tests/test_backend_parity.py" in pytest_command

    def test_changed_test_file_is_run_but_not_typechecked_as_production(self):
        steps = local_ci.build_changed_steps(["geno/tests/test_lexer.py"])
        by_name = {step.name: step for step in steps}

        assert "mypy-changed" not in by_name
        assert by_name["pytest-changed"].command[-1] == "geno/tests/test_lexer.py"

    def test_production_python_change_runs_the_debt_ratchets(self):
        steps = local_ci.build_changed_steps(["geno/_runtime_support.py"])

        assert "ci-dx-ratchets" in [step.name for step in steps]

    def test_deleted_production_python_selects_debt_ratchets(self):
        steps = local_ci.build_changed_steps(["geno/parser_obsolete.py"])
        assert "ci-dx-ratchets" in [step.name for step in steps]
        assert "ruff-check-changed" not in [step.name for step in steps]

    @pytest.mark.parametrize(
        ("path", "targets"),
        [
            (
                "geno/tests/golden/typechecker/call_named_args_ok.expected",
                ["test_typechecker_semantic_golden.py"],
            ),
            (
                "geno/tests/fuzzing/arith.py",
                ["test_backend_parity.py", "test_differential_fuzzing.py"],
            ),
            (
                "geno/lsp_server.py",
                [
                    "test_lsp.py",
                    "test_lsp_cache.py",
                    "test_lsp_helpers.py",
                    "test_lsp_typed.py",
                ],
            ),
            (".dockerignore", ["test_packaging.py"]),
            ("Dockerfile", ["test_packaging.py"]),
        ],
    )
    def test_shared_inputs_run_their_consumer_suites(self, path, targets):
        steps = local_ci.build_changed_steps([path])
        pytest_command = next(
            step for step in steps if step.name == "pytest-changed"
        ).command
        for filename in targets:
            assert f"geno/tests/{filename}" in pytest_command

    def test_vscode_only_runs_its_extension_gate(self):
        steps = local_ci.build_changed_steps(["vscode-geno/src/extension.ts"])
        gate = next(step for step in steps if step.name == "release-gate-vscode")
        assert gate.command == ("bash", "scripts/release-gate-vscode.sh")
        assert gate.env["PYTHON"] == sys.executable
        assert "release-gate-vscode" not in [
            step.name for step in local_ci.build_changed_steps(["geno/formatter.py"])
        ]

    def test_test_only_change_skips_the_debt_ratchets(self):
        steps = local_ci.build_changed_steps(["geno/tests/test_lexer.py"])

        assert "ci-dx-ratchets" not in [step.name for step in steps]

    @pytest.mark.timeout(600)
    def test_file_scoped_mypy_agrees_with_the_full_profile(self):
        """Files that pass ``mypy geno/`` also pass when they are named alone."""
        steps = local_ci.build_changed_steps(
            ["geno/builtins.py", "geno/interpreter.py"]
        )
        mypy_step = next(step for step in steps if step.name == "mypy-changed")

        result = subprocess.run(
            mypy_step.command,
            cwd=local_ci.REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stdout

    def test_non_python_change_runs_tests_and_validators_only(self):
        steps = local_ci.build_changed_steps(["geno/std/List.geno"])

        assert [step.name for step in steps] == [
            "pytest-changed",
            "validate-spec",
            "selfhost-parity",
            "tests-accompany-change",
        ]

    def test_product_change_without_a_test_change_is_flagged_not_failed(self):
        steps = local_ci.build_changed_steps(["geno/std/List.geno"])
        flag = steps[-1]

        assert flag.name == "tests-accompany-change"
        assert flag.soft_fail_issue == "product code changed and no test did"
        assert run_steps([flag]) == 0

    def test_product_change_with_a_test_change_is_not_flagged(self):
        steps = local_ci.build_changed_steps(
            ["geno/std/List.geno", "geno/tests/test_stdlib.py"]
        )

        assert "tests-accompany-change" not in [step.name for step in steps]

    def test_standalone_examples_check_the_actual_changed_files(self):
        paths = ["examples/fibonacci.geno", "examples/apps/calculator.geno"]
        steps = local_ci.build_changed_steps(paths)
        assert [
            step.command[-1]
            for step in steps
            if step.command and step.command[1:4] == ("-m", "geno", "check")
        ] == sorted(paths)

    def test_nested_example_edits_check_the_manifest_project_once(self):
        project = "examples/apps/geno-check"
        paths = [
            f"{project}/{name}"
            for name in ("geno.toml", "CsvRules.geno", "Removed.geno")
        ]
        steps = local_ci.build_changed_steps(paths)
        assert [
            step.command
            for step in steps
            if step.command and step.command[1:4] == ("-m", "geno", "check")
        ] == [(sys.executable, "-m", "geno", "check", project)]

    def test_deleted_path_still_selects_its_subsystem(self):
        steps = local_ci.build_changed_steps(["geno/std/Removed.geno"])

        assert "selfhost-parity" in [step.name for step in steps]

    def test_unmapped_path_is_an_error_naming_the_table(self):
        with pytest.raises(ValueError, match="Add each path to SUBSYSTEMS"):
            local_ci.build_changed_steps(["brand_new_dir/thing.py"])

    def test_no_changes_is_an_error(self):
        with pytest.raises(ValueError, match="No changed paths"):
            local_ci.build_changed_steps([])

    def test_unvalidated_only_change_selects_nothing(self):
        with pytest.raises(ValueError, match="select no validation steps"):
            local_ci.build_changed_steps(["LICENSE"])


class TestChangedPaths:
    def _repo(self, tmp_path, monkeypatch):
        def git(*args):
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                cwd=tmp_path,
                check=True,
                capture_output=True,
            )

        git("init", "-q", "-b", "main")
        (tmp_path / "kept.py").write_text("x = 1\n")
        (tmp_path / "edited.py").write_text("x = 1\n")
        git("add", "-A")
        git("commit", "-q", "-m", "chore: base")
        monkeypatch.setattr(local_ci, "REPO_ROOT", tmp_path)
        return git

    def test_lists_committed_staged_unstaged_and_untracked(self, tmp_path, monkeypatch):
        git = self._repo(tmp_path, monkeypatch)
        git("checkout", "-q", "-b", "work")
        (tmp_path / "committed.py").write_text("x = 1\n")
        git("add", "-A")
        git("commit", "-q", "-m", "feat: add")
        (tmp_path / "staged.py").write_text("x = 1\n")
        git("add", "staged.py")
        (tmp_path / "edited.py").write_text("x = 2\n")
        (tmp_path / "untracked.py").write_text("x = 1\n")

        assert local_ci.changed_paths() == [
            "committed.py",
            "edited.py",
            "staged.py",
            "untracked.py",
        ]

    def test_includes_both_sides_of_rename_and_preserves_git_path_names(
        self, tmp_path, monkeypatch
    ):
        git = self._repo(tmp_path, monkeypatch)
        renamed = "renamed-é.py"
        git("mv", "kept.py", renamed)
        untracked = "new-é.py"
        (tmp_path / untracked).write_text("x = 0\n")
        expected = ["kept.py", renamed, untracked]
        if os.name != "nt":
            # A newline is part of one POSIX filename, not a path separator.
            newline = "new\nfile.py"
            (tmp_path / newline).touch()
            expected.append(newline)
        assert local_ci.changed_paths("HEAD") == sorted(expected)

    def test_explicit_base_overrides_the_default(self, tmp_path, monkeypatch):
        git = self._repo(tmp_path, monkeypatch)
        (tmp_path / "second.py").write_text("x = 1\n")
        git("add", "-A")
        git("commit", "-q", "-m", "feat: second")

        assert local_ci.changed_paths() == []
        assert local_ci.changed_paths("HEAD~1") == ["second.py"]

    def test_main_reports_a_clean_tree_as_usage_error(
        self, tmp_path, monkeypatch, capsys
    ):
        self._repo(tmp_path, monkeypatch)

        assert main(["changed"]) == 2
        assert "No changed paths" in capsys.readouterr().err

    def test_main_routes_changed_mode_to_its_plan(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(local_ci, "changed_paths", lambda base: ["geno/lexer.py"])

        def fake_run_steps(steps, dry_run=False, keep_going=False):
            seen["names"] = [step.name for step in steps]
            seen["dry_run"] = dry_run
            return 0

        monkeypatch.setattr(local_ci, "run_steps", fake_run_steps)

        assert main(["changed", "--dry-run"]) == 0
        assert seen["dry_run"] is True
        assert "pytest-changed" in seen["names"]
        assert "validate-spec" in seen["names"]


def test_modes_constant_matches_the_parser():
    for mode in local_ci.MODES:
        args = local_ci._parse_args([mode, "--dry-run"])
        assert args.mode == mode
