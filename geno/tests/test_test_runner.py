"""Tests for geno test runner."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from geno.harness import HarnessResult
from geno.sandbox import SandboxConfig
from geno.test_runner import (
    SuiteResult,
    discover_files,
    run_project_test_suite,
    run_test_suite,
)
from geno.tests.project_resolution_fixture_helpers import (
    write_dependency_private_collision_fixture,
)
from geno.tokens import SourceLocation
from geno.values import GenoRuntimeError


def _first_harness_result(result: SuiteResult) -> HarnessResult:
    harness_result = result.file_results[0].harness_result
    assert harness_result is not None
    return harness_result


class TestDiscoverFiles:
    def test_single_file(self, tmp_path):
        f = tmp_path / "test.geno"
        f.write_text("func main() -> Int\n    return 1\nend func\n")
        assert discover_files(f) == [f]

    def test_legacy_gen_single_file(self, tmp_path):
        f = tmp_path / "test.gen"
        f.write_text("func main() -> Int\n    return 1\nend func\n")
        assert discover_files(f) == [f]

    def test_non_geno_file(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("print('hi')")
        assert discover_files(f) == []

    def test_directory(self, tmp_path):
        (tmp_path / "a.geno").write_text("")
        (tmp_path / "b.geno").write_text("")
        (tmp_path / "c.txt").write_text("")
        files = discover_files(tmp_path)
        assert len(files) == 2
        assert all(f.suffix == ".geno" for f in files)

    def test_recursive(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (tmp_path / "a.geno").write_text("")
        (sub / "b.geno").write_text("")
        files = discover_files(tmp_path)
        assert len(files) == 2


class TestRunTestSuite:
    def test_passing_examples(self, tmp_path):
        f = tmp_path / "math.geno"
        f.write_text(
            "func double(x: Int) -> Int\n"
            "    example 3 -> 6\n"
            "    example 0 -> 0\n"
            "    return x * 2\n"
            "end func\n"
        )
        result = run_test_suite([f])
        assert result.success
        assert result.total == 2
        assert result.passed == 2
        assert result.failed == 0

    def test_failing_example(self, tmp_path):
        f = tmp_path / "bad.geno"
        f.write_text(
            "func broken(x: Int) -> Int\n    example 3 -> 999\n    return x\nend func\n"
        )
        result = run_test_suite([f])
        assert not result.success
        assert result.failed == 1

    def test_float_examples_allow_rounding_noise(self, tmp_path):
        f = tmp_path / "floats.geno"
        f.write_text(
            "func noisy() -> Float\n"
            "    example () -> 0.3\n"
            "    return 0.1 + 0.2\n"
            "end func\n"
            "\n"
            "func noisy_vec() -> Vec[Float]\n"
            "    example () -> vec_from_list([0.3])\n"
            "    return vec_from_list([0.1 + 0.2])\n"
            "end func\n"
        )

        result = run_test_suite([f])

        assert result.success
        assert result.total == 2
        assert result.passed == 2

    def test_parse_error_reported(self, tmp_path):
        f = tmp_path / "invalid.geno"
        f.write_text("this is not valid geno code!!!")
        result = run_test_suite([f])
        assert not result.success
        assert result.errors == 1
        assert result.file_results[0].error is not None

    def test_filter_by_name(self, tmp_path):
        f = tmp_path / "funcs.geno"
        f.write_text(
            "func add(x: Int, y: Int) -> Int\n"
            "    example 1, 2 -> 3\n"
            "    return x + y\n"
            "end func\n"
            "\n"
            "func sub(x: Int, y: Int) -> Int\n"
            "    example 5, 3 -> 2\n"
            "    return x - y\n"
            "end func\n"
        )
        result = run_test_suite([f], filter_pattern="add")
        assert result.total == 1
        assert result.passed == 1

    def test_no_examples_file(self, tmp_path):
        f = tmp_path / "empty.geno"
        f.write_text("func main() -> Int\n    return 42\nend func\n")
        result = run_test_suite([f])
        assert result.success
        assert result.total == 0

    def test_multiple_files(self, tmp_path):
        (tmp_path / "a.geno").write_text(
            "func inc(x: Int) -> Int\n    example 1 -> 2\n    return x + 1\nend func\n"
        )
        (tmp_path / "b.geno").write_text(
            "func dec(x: Int) -> Int\n    example 5 -> 4\n    return x - 1\nend func\n"
        )
        files = discover_files(tmp_path)
        result = run_test_suite(files)
        assert result.success
        assert result.total == 2
        assert len(result.file_results) == 2

    def test_test_block_honors_explicit_step_limit(self, tmp_path):
        f = tmp_path / "loop.geno"
        f.write_text(
            "func spin() -> Int\n"
            "    var i = 0\n"
            "    while true do\n"
            "        i = i + 1\n"
            "    end while\n"
            "    return i\n"
            "end func spin\n\n"
            'test "loop is bounded"\n'
            "    assert spin() == 0\n"
            "end test\n"
        )

        result = run_test_suite(
            [f],
            sandbox_config=SandboxConfig(timeout=5.0, max_steps=20),
        )

        assert not result.success
        assert result.failed == 1
        harness_result = result.file_results[0].harness_result
        assert harness_result is not None
        violation = harness_result.violations[0]
        assert violation.kind == "test"
        assert "Step limit exceeded" in violation.message

    def test_example_honors_explicit_step_limit(self, tmp_path):
        f = tmp_path / "example_loop.geno"
        f.write_text(
            "func spin() -> Int\n"
            "    example () -> 0\n"
            "    var i = 0\n"
            "    while true do\n"
            "        i = i + 1\n"
            "    end while\n"
            "    return i\n"
            "end func spin\n"
        )

        result = run_test_suite(
            [f],
            sandbox_config=SandboxConfig(timeout=5.0, max_steps=20),
        )

        assert not result.success
        assert result.failed == 1
        harness_result = result.file_results[0].harness_result
        assert harness_result is not None
        violation = harness_result.violations[0]
        assert violation.kind == "example"
        assert "Step limit exceeded" in violation.message

    def test_recursive_directory_does_not_execute_nested_project_main(self, tmp_path):
        app_dir = tmp_path / "apps" / "nested-app"
        app_dir.mkdir(parents=True)
        (app_dir / "geno.toml").write_text('entrypoint = "Main"\nfiles = ["Main"]\n')
        main_file = app_dir / "Main.geno"
        main_file.write_text(
            "func helper() -> Int\n"
            "    example () -> 1\n"
            "    return 1\n"
            "end func\n\n"
            "func main() -> Int\n"
            "    return 1 / 0\n"
            "end func\n"
        )

        files = discover_files(tmp_path / "apps")
        result = run_test_suite(files)

        assert files == [main_file]
        assert result.success
        assert result.total == 1
        assert result.passed == 1

    def test_to_dict(self, tmp_path):
        f = tmp_path / "test.geno"
        # `id` is a Python host intrinsic and so a reserved runtime name; the
        # default `geno run` rejects it, so the fixture uses a runnable name.
        f.write_text(
            "func identity(x: Int) -> Int\n"
            "    example 42 -> 42\n"
            "    return x\n"
            "end func\n\n"
            '@untested("entry point")\n'
            "func main() -> Int\n"
            "    return identity(42)\n"
            "end func\n"
        )
        result = run_test_suite([f])
        d = result.to_dict()
        assert d["success"] is True
        assert d["total"] == 1
        assert d["untested"] == 1
        assert len(d["files"]) == 1
        assert d["files"][0]["untested"] == [
            {"function": "main", "reason": "entry point"}
        ]

    def test_cli_json_includes_untested_and_can_fail_on_it(self, tmp_path):
        f = tmp_path / "test.geno"
        f.write_text(
            '@untested("entry point")\nfunc main() -> Int\n    return 1\nend func\n'
        )

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "test",
                "--json",
                "--fail-on-untested",
                str(f),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        payload = json.loads(result.stdout)
        assert result.returncode != 0
        assert payload["success"] is False
        assert payload["untested"] == 1
        assert payload["files"][0]["untested"] == [
            {"function": "main", "reason": "entry point"}
        ]

    def test_with_imports(self, tmp_path):
        (tmp_path / "Utils.geno").write_text(
            "func double(x: Int) -> Int\n"
            "    example 3 -> 6\n"
            "    return x * 2\n"
            "end func\n"
        )
        (tmp_path / "Main.geno").write_text(
            "import Utils\n\n"
            "func quadruple(x: Int) -> Int\n"
            "    example 3 -> 12\n"
            "    return double(double(x))\n"
            "end func\n"
        )
        result = run_test_suite([tmp_path / "Main.geno"])
        assert result.success
        assert result.total == 1


class TestImplMethodExamples:
    """Regression tests for #662 / F-0022: ``geno test`` must descend
    into ``impl`` blocks.  Previously ``_run_examples`` iterated
    ``interp.functions`` — which excludes impl methods — so examples on
    trait implementations were silently skipped."""

    def test_impl_method_example_is_exercised(self, tmp_path):
        f = tmp_path / "shapes.geno"
        f.write_text(
            """
type Circle = MkCircle(radius: Int)

trait Describable
    func describe(self: Self) -> String
end trait

impl Describable for Circle
    func describe(self: Circle) -> String
        example MkCircle(5) -> "Circle"
        return "Circle"
    end func
end impl

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        assert result.success
        assert result.total == 1
        assert result.passed == 1
        assert result.failed == 0

    def test_filter_pattern_matches_impl_method_base_name(self, tmp_path):
        """``--filter describe`` must still select the impl method
        now that impl harnesses use qualified names (F-0022 polish)."""
        f = tmp_path / "shapes.geno"
        f.write_text(
            """
type Circle = MkCircle(radius: Int)

trait Describable
    func describe(self: Self) -> String
end trait

impl Describable for Circle
    func describe(self: Circle) -> String
        example MkCircle(5) -> "Circle"
        return "Circle"
    end func
end impl

func other(x: Int) -> Int
    example 1 -> 1
    return x
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f], filter_pattern="describe")
        assert result.success
        # Matches the impl method, not `other`
        assert result.total == 1
        assert result.passed == 1

    def test_filter_pattern_matches_legacy_target_method_alias(self, tmp_path):
        """A filter like ``Circle.describe`` should keep working even though
        the canonical harness name now includes the trait to avoid collisions."""
        f = tmp_path / "shapes.geno"
        f.write_text(
            """
type Circle = MkCircle(radius: Int)

trait Describable
    func describe(self: Self) -> String
end trait

impl Describable for Circle
    func describe(self: Circle) -> String
        example MkCircle(5) -> "Circle"
        return "Circle"
    end func
end impl

func other(x: Int) -> Int
    example 1 -> 1
    return x
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f], filter_pattern="Circle.describe")
        assert result.success
        assert result.total == 1
        assert result.passed == 1

    def test_impl_method_violation_surfaces(self, tmp_path):
        """A broken impl method is reported (not silently skipped)."""
        f = tmp_path / "shapes.geno"
        f.write_text(
            """
type Square = MkSquare(side: Int)

trait Describable
    func describe(self: Self) -> String
end trait

impl Describable for Square
    func describe(self: Square) -> String
        example MkSquare(3) -> "Square"
        return "WRONG"
    end func
end impl

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        assert not result.success
        assert result.failed == 1
        violation = _first_harness_result(result).violations[0]
        assert violation.function == "Square.Describable.describe"
        assert violation.kind == "example"


class TestContractViolationClassification:
    """Regression tests for #662 / F-0021: ``requires`` / ``ensures``
    failures are labelled as such by the test report instead of being
    collapsed into generic ``example`` failures."""

    def test_requires_violation_is_labelled_requires(self, tmp_path):
        f = tmp_path / "bad_requires.geno"
        f.write_text(
            """
func sqrt(x: Int) -> Int
    requires x >= 0
    example -1 -> 0
    return 0
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        assert result.failed == 1
        violations = _first_harness_result(result).violations
        assert len(violations) == 1
        assert violations[0].kind == "requires"
        assert "Precondition failed" in violations[0].message

    def test_ensures_violation_is_labelled_ensures(self, tmp_path):
        f = tmp_path / "bad_ensures.geno"
        f.write_text(
            """
func abs_broken(x: Int) -> Int
    ensures result >= 0
    example -5 -> -5
    return x
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        assert result.failed == 1
        violations = _first_harness_result(result).violations
        assert len(violations) == 1
        assert violations[0].kind == "ensures"
        assert "Postcondition failed" in violations[0].message

    def test_plain_example_mismatch_remains_example_kind(self, tmp_path):
        """Sanity: a plain value mismatch (no requires/ensures involved)
        stays categorised as ``example`` — we only re-classify the
        runtime failures produced by contract enforcement."""
        f = tmp_path / "plain.geno"
        f.write_text(
            """
func broken(x: Int) -> Int
    example 3 -> 999
    return x
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        assert result.failed == 1
        violations = _first_harness_result(result).violations
        assert len(violations) == 1
        assert violations[0].kind == "example"

    def test_user_runtime_message_containing_contract_text_stays_example(
        self, tmp_path
    ):
        """Only the raw contract prefixes should reclassify failures; user
        errors that merely mention the words should remain ordinary example
        failures."""
        f = tmp_path / "tricky.geno"
        f.write_text(
            """
func tricky(x: Int) -> Int
    example 1 -> 1
    panic("user says: Precondition failed: demo(x: 1) requires x > 0")
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        assert result.failed == 1
        violations = _first_harness_result(result).violations
        assert len(violations) == 1
        assert violations[0].kind == "example"

    def test_user_panic_with_the_contract_prefix_stays_example(self, tmp_path):
        """The kind comes from ``ContractViolationError.clause``, not the
        message (proposal 0017), so even a panic that starts with a contract
        prefix is an ordinary example failure."""
        f = tmp_path / "prefixed.geno"
        f.write_text(
            """
func prefixed(x: Int) -> Int
    example 1 -> 1
    panic("Precondition failed: prefixed(x: 1) requires x > 0")
end func

func main() -> Int
    return 0
end func
"""
        )
        result = run_test_suite([f])
        violations = _first_harness_result(result).violations
        assert [v.kind for v in violations] == ["example"]

    def test_contract_failures_are_classified_by_clause(self, tmp_path):
        f = tmp_path / "contracts.geno"
        f.write_text(
            """
func pos(x: Int) -> Int
    requires x > 0
    example 0 -> 0
    return x
end func

func neg(x: Int) -> Int
    ensures result < 0
    example 1 -> 1
    return x
end func
"""
        )
        result = run_test_suite([f])
        kinds = {v.function: v.kind for v in _first_harness_result(result).violations}
        assert kinds == {"pos": "requires", "neg": "ensures"}


class TestProjectTestSuite:
    """Tests for run_project_test_suite (multi-module via ProjectGraph)."""

    def test_missing_target_becomes_clear_suite_error(self):
        """Missing project targets should preserve a clear file-not-found message."""
        missing = Path("/definitely/missing/geno-project")

        result = run_project_test_suite(missing)

        assert result.success is False
        assert result.errors == 1
        assert result.total == 0
        assert len(result.file_results) == 1
        assert (
            result.file_results[0].error == f"Project Error: File not found: {missing}"
        )

    def test_project_name_collision_becomes_suite_error(self, tmp_path):
        """Project-level resolver failures should not escape as exceptions."""
        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App", "Utils"]\n\n'
            '[dependencies.utils]\ngit = "https://example.com/utils.git"\n'
        )
        (tmp_path / "App.geno").write_text(
            "import Utils\n"
            '@untested("entry point")\n'
            "func main() -> Int\n"
            "  return helper()\n"
            "end func\n"
        )
        (tmp_path / "Utils.geno").write_text(
            "func helper() -> Int\n  example () -> 1\n  return 1\nend func\n"
        )
        dep_dir = tmp_path / "geno_modules" / "utils"
        dep_dir.mkdir(parents=True)
        (dep_dir / "Utils.geno").write_text(
            "func helper() -> Int\n  example () -> 2\n  return 2\nend func\n"
        )

        result = run_project_test_suite(tmp_path)

        assert result.success is False
        assert result.errors == 1
        assert result.total == 0
        assert len(result.file_results) == 1
        assert result.file_results[0].error is not None
        assert "Project Error:" in result.file_results[0].error
        assert "Module name collision" in result.file_results[0].error

    def test_dependency_private_module_collisions_do_not_break_suite(self, tmp_path):
        """Dependency-private helpers can reuse stems across different packages."""
        write_dependency_private_collision_fixture(tmp_path)

        result = run_project_test_suite(tmp_path)

        assert result.success is True
        assert result.errors == 0
        assert result.failed == 0
        assert result.total == 5

    def test_runtime_load_error_becomes_suite_error(self, tmp_path, monkeypatch):
        """Expected interpreter runtime errors should be normalized."""
        (tmp_path / "geno.toml").write_text('entrypoint = "App"\nfiles = ["App"]\n')
        (tmp_path / "App.geno").write_text(
            '@untested("entry point")\nfunc main() -> Int\n  return 1\nend func\n'
        )

        def _boom(self, program, modules=None, execute_main=True):
            raise GenoRuntimeError("boom")

        monkeypatch.setattr("geno.interpreter.Interpreter.run", _boom)

        result = run_project_test_suite(tmp_path)

        assert result.success is False
        assert result.errors == 1
        assert result.file_results[0].error == "Runtime Error: Runtime Error: boom"

    def test_unexpected_loader_bug_is_not_swallowed(self, tmp_path, monkeypatch):
        """Unexpected implementation bugs should still surface to the caller."""
        (tmp_path / "geno.toml").write_text('entrypoint = "App"\nfiles = ["App"]\n')
        (tmp_path / "App.geno").write_text(
            '@untested("entry point")\nfunc main() -> Int\n  return 1\nend func\n'
        )

        def _boom(self, program, modules=None, execute_main=True):
            raise AttributeError("unexpected bug")

        monkeypatch.setattr("geno.interpreter.Interpreter.run", _boom)

        with pytest.raises(AttributeError, match="unexpected bug"):
            run_project_test_suite(tmp_path)

    def test_examples_from_all_modules(self, tmp_path):
        """Examples in imported modules are discovered and tested."""
        (tmp_path / "geno.toml").write_text(
            'entrypoint = "Main"\nfiles = ["Main", "Math"]\n'
        )
        (tmp_path / "Math.geno").write_text(
            "func double(x: Int) -> Int\n  example 3 -> 6\n  return x * 2\nend func\n"
        )
        (tmp_path / "Main.geno").write_text(
            "import Math\n"
            "func quadruple(x: Int) -> Int\n"
            "  example 2 -> 8\n"
            "  return double(double(x))\n"
            "end func\n"
        )

        result = run_project_test_suite(tmp_path)
        assert result.success
        # 1 example from Math.double + 1 from Main.quadruple
        assert result.total == 2
        assert result.passed == 2
        assert len(result.file_results) == 2

    def test_manifest_target_type_errors_fail_project_suite(self, tmp_path):
        """Project tests must enforce the same manifest target as geno check."""
        (tmp_path / "geno.toml").write_text(
            'entrypoint = "Main"\nfiles = ["Main"]\ntargets = ["python-cli"]\n'
        )
        (tmp_path / "Main.geno").write_text(
            "func main() -> Int\n  return screen_width()\nend func\n"
        )

        result = run_project_test_suite(tmp_path)

        assert result.success is False
        assert result.errors == 1
        assert result.file_results[0].error is not None
        assert "screen_width" in result.file_results[0].error
        assert "python-cli" in result.file_results[0].error

    def test_cross_module_dependencies_resolve(self, tmp_path):
        """Cross-module function calls work during test execution."""
        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App", "Lib"]\n'
        )
        (tmp_path / "Lib.geno").write_text(
            "func inc(x: Int) -> Int\n  example 0 -> 1\n  return x + 1\nend func\n"
        )
        (tmp_path / "App.geno").write_text(
            "import Lib\n"
            "func add_two(x: Int) -> Int\n"
            "  example 5 -> 7\n"
            "  return inc(inc(x))\n"
            "end func\n"
        )

        result = run_project_test_suite(tmp_path)
        assert result.success
        assert result.total == 2
        assert result.passed == 2

    def test_filter_pattern_applies(self, tmp_path):
        """Filter pattern limits which examples are tested."""
        (tmp_path / "geno.toml").write_text('files = ["Funcs"]\n')
        (tmp_path / "Funcs.geno").write_text(
            "func add(x: Int, y: Int) -> Int\n"
            "  example 1, 2 -> 3\n"
            "  return x + y\n"
            "end func\n"
            "\n"
            "func sub(x: Int, y: Int) -> Int\n"
            "  example 5, 3 -> 2\n"
            "  return x - y\n"
            "end func\n"
        )

        result = run_project_test_suite(tmp_path, filter_pattern="add")
        assert result.total == 1
        assert result.passed == 1

    def test_single_file_path_resolves_sibling_imports(self, tmp_path):
        """Direct file targets still pull in sibling imports without geno.toml."""
        (tmp_path / "Utils.geno").write_text(
            "func double(x: Int) -> Int\n  example 3 -> 6\n  return x * 2\nend func\n"
        )
        main_file = tmp_path / "Main.geno"
        main_file.write_text(
            "import Utils\n"
            "func quadruple(x: Int) -> Int\n"
            "  example 2 -> 8\n"
            "  return double(double(x))\n"
            "end func\n"
        )

        result = run_project_test_suite(main_file)

        assert result.success
        assert result.total == 2
        assert result.passed == 2
        assert {Path(fr.path).name for fr in result.file_results} == {
            "Main.geno",
            "Utils.geno",
        }


class TestTestErrorDetail:
    """M-28: internal toolchain errors during a test run must be logged with
    a traceback and tagged with the exception type, not masqueraded as a plain
    user test failure with only str(e)."""

    def test_geno_facing_error_is_unchanged_and_not_logged(self, caplog):
        from geno.test_runner import _test_error_detail

        exc = GenoRuntimeError("Precondition failed: x > 0")
        with caplog.at_level("ERROR", logger="geno.test_runner"):
            detail = _test_error_detail(exc)

        assert detail == str(exc)
        assert not any(
            "Internal error while running tests" in rec.message
            for rec in caplog.records
        )

    def test_internal_error_is_tagged_and_logged(self, caplog):
        from geno.test_runner import _test_error_detail

        exc = AttributeError("'NoneType' object has no attribute 'items'")
        with caplog.at_level("ERROR", logger="geno.test_runner"):
            detail = _test_error_detail(exc)

        # Type name prefixed so the failure is not misattributed to user code.
        assert detail.startswith("AttributeError:")
        assert "items" in detail
        # And the traceback is captured server-side.
        assert any(
            "Internal error while running tests" in rec.message
            and rec.exc_info is not None
            for rec in caplog.records
        )

    def test_type_error_is_geno_facing_not_internal(self, caplog):
        """A user type error must render cleanly (single-file `geno test` path),
        not be tagged/logged as an internal toolchain defect."""
        from geno.test_runner import _test_error_detail
        from geno.tokens import SourceLocation
        from geno.types import GenoTypeError

        loc = SourceLocation(line=1, column=1, filename="x.geno")
        exc = GenoTypeError("cannot apply '+' to Int, String", loc)
        with caplog.at_level("ERROR", logger="geno.test_runner"):
            detail = _test_error_detail(exc)

        assert detail == str(exc)
        assert not any(
            "Internal error while running tests" in rec.message
            for rec in caplog.records
        )

    def test_single_file_type_error_reports_cleanly(self, tmp_path, caplog):
        """End-to-end: `geno test` on a single file with a type error reports it
        as a clean file error without logging a fake internal defect."""
        from geno.test_runner import run_test_suite

        src = tmp_path / "Bad.geno"
        src.write_text(
            'func bad(x: Int) -> Int\n  example bad(1) -> 1\n  return x + "s"\nend func\n'
        )
        with caplog.at_level("ERROR", logger="geno.test_runner"):
            result = run_test_suite([src])

        # The file is reported with an error, but it is not the internal-defect
        # message and no internal-error traceback was logged.
        assert not result.success
        assert not any(
            "Internal error while running tests" in rec.message
            for rec in caplog.records
        )

    @pytest.mark.parametrize(
        ("filename", "content", "error"),
        [
            ("my-script.geno", b"", "Project Error: Invalid module name 'my-script'"),
            ("na\u00efve.geno", b"", "Project Error: Invalid module name"),
            ("Bad.geno", b"\xff\xfe", "Module Error: "),
            ("Main.geno", b"import Main\n", "Project Error: Circular import"),
            ("geno.toml", b"entrypoint = \n", "Manifest Error: "),
        ],
    )
    def test_user_mistakes_are_not_internal_errors(
        self, tmp_path, caplog, filename, content, error
    ):
        from geno.test_runner import run_test_suite

        source = tmp_path / "Main.geno"
        source.write_text("func main() -> Int\n  return 0\nend func\n")
        path = tmp_path / filename
        path.write_bytes(content)
        target = path if path.suffix == ".geno" else source
        with caplog.at_level("ERROR", logger="geno.test_runner"):
            result = run_test_suite([target])

        assert result.file_results[0].error.startswith(error)
        assert not caplog.records


class TestRejectionExampleExplanation:
    """`geno test` runs examples itself rather than through
    ``Interpreter._verify_examples``, so the requires-rejects-its-own-example
    explanation has to reach this path too (#73)."""

    _ROMAN = (
        "func to_roman(n: Int) -> Result[String, String]\n"
        "    requires n >= 1\n"
        '    example 1 -> Ok("I")\n'
        '    example 0 -> Err("out of range")\n'
        "    if n < 1 then\n"
        '        return Err("out of range")\n'
        "    end if\n"
        '    return Ok("I")\n'
        "end func to_roman\n"
    )

    def test_conflict_is_explained_in_the_test_report(self, tmp_path):
        f = tmp_path / "roman.geno"
        f.write_text(self._ROMAN)

        harness_result = _first_harness_result(run_test_suite([f]))

        assert harness_result.failed == 1
        message = harness_result.violations[0].message
        assert (
            "Precondition failed: to_roman(n: 0) requires n >= 1: "
            "this example expects Err"
        ) in message

    def test_violation_is_still_classified_as_a_requires_failure(self, tmp_path):
        """The explanation is re-raised with the violation's structured fields
        (``with_message``), which ``_classify_runtime_failure`` reads, so the
        report still separates a contract violation from a plain wrong-answer
        example."""
        f = tmp_path / "roman.geno"
        f.write_text(self._ROMAN)

        harness_result = _first_harness_result(run_test_suite([f]))

        assert harness_result.violations[0].kind == "requires"

    def test_unrelated_precondition_failure_is_untouched(self, tmp_path):
        f = tmp_path / "half.geno"
        f.write_text(
            "func half(n: Int) -> Int\n"
            "    requires n >= 10\n"
            "    example 2 -> 1\n"
            "    return n / 2\n"
            "end func half\n"
        )

        harness_result = _first_harness_result(run_test_suite([f]))

        violation = harness_result.violations[0]
        assert violation.kind == "requires"
        assert violation.message.endswith(
            "Precondition failed: half(n: 2) requires n >= 10"
        )


class TestPropertyChecks:
    """``geno test --properties`` in the runner (proposal 0017).

    Property results ride alongside the example results: they never change
    the example counts, a failed property fails the suite, and the JSON
    payload of a run without them is unchanged.
    """

    _ABS_BUG = (
        "func abs_val(n: Int) -> Int\n"
        "    ensures result >= 0\n"
        "    example 3 -> 3\n"
        "    if n >= 0 then\n"
        "        return n\n"
        "    end if\n"
        "    return n\n"
        "end func\n"
    )

    def test_to_dict_without_properties_is_unchanged(self, tmp_path):
        f = tmp_path / "abs.geno"
        f.write_text(self._ABS_BUG)

        result = run_test_suite([f])

        assert result.property_config is None
        assert result.file_results[0].properties is None
        assert result.property_report() is None
        data = result.to_dict()
        assert list(data) == [
            "files",
            "total",
            "passed",
            "failed",
            "errors",
            "untested",
            "success",
        ]
        assert list(data["files"][0]) == [
            "path",
            "total",
            "passed",
            "failed",
            "untested",
            "violations",
            "elapsed_ms",
        ]
        assert data["success"] is True

    def test_a_property_failure_fails_the_suite_but_not_the_counts(self, tmp_path):
        from geno.property_check import PropertyConfig

        f = tmp_path / "abs.geno"
        f.write_text(self._ABS_BUG)

        plain = run_test_suite([f])
        result = run_test_suite([f], properties=PropertyConfig())

        assert (result.total, result.passed, result.failed) == (1, 1, 0)
        assert result.property_failures == 1
        assert result.success is False
        # The examples ran exactly as they do without property checks.
        assert result.file_results[0].harness_result == (
            plain.file_results[0].harness_result
        )
        data = result.to_dict()
        assert data["success"] is False
        assert data["properties"]["failed"] == 1
        (entry,) = data["properties"]["functions"]
        assert entry["path"] == str(f)
        assert entry["counterexample"]["arguments"] == "-1"

    def test_the_suite_filter_selects_the_properties(self, tmp_path):
        from geno.property_check import PropertyConfig

        f = tmp_path / "two.geno"
        f.write_text(
            self._ABS_BUG + "\nfunc double(n: Int) -> Int\n"
            "    example 2 -> 4\n"
            "    return n * 2\n"
            "end func\n"
        )

        result = run_test_suite(
            [f],
            filter_pattern="double",
            properties=PropertyConfig(filter_pattern="abs_val"),
        )

        assert result.property_config is not None
        assert result.property_config.filter_pattern == "double"
        assert [r.function for r in result.property_results] == ["double"]
        assert result.success is True

    def test_project_mode_checks_only_the_projects_own_modules(self, tmp_path):
        from geno.property_check import PropertyConfig

        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App"]\n\n'
            '[dependencies.alpha]\ngit = "https://example.com/alpha.git"\n'
        )
        alpha = tmp_path / "geno_modules" / "alpha" / "Alpha.geno"
        alpha.parent.mkdir(parents=True)
        # A dependency's bug is not the project's to fix: its examples run,
        # its properties are not checked.
        alpha.write_text(self._ABS_BUG)
        (tmp_path / "App.geno").write_text(
            "import Alpha\n"
            "import List\n"
            "\n"
            "func uses(n: Int) -> Int\n"
            "    example 1 -> 1\n"
            "    return n\n"
            "end func\n"
        )

        result = run_project_test_suite(tmp_path, properties=PropertyConfig())

        tested = {Path(fr.path).name for fr in result.file_results}
        assert {"Alpha.geno", "List.geno", "App.geno"} <= tested
        assert [r.function for r in result.property_results] == ["uses"]
        assert result.success is True

    def test_a_project_error_still_reports_the_property_settings(self, tmp_path):
        from geno.property_check import PropertyConfig

        (tmp_path / "geno.toml").write_text('entrypoint = "App"\nfiles = ["App"]\n')
        (tmp_path / "App.geno").write_text(
            "func f(n: Int) -> Int\n    return n\nend func\n"
        )

        result = run_project_test_suite(tmp_path, properties=PropertyConfig(seed=5))

        assert result.errors == 1
        assert result.to_dict()["properties"]["seed"] == 5
        assert result.property_results == []


class TestRuntimeFailureReports:
    """Runtime failures in examples (proposal 0018)."""

    SOURCE = (
        "func inner(n: Int) -> Int\n"
        "    example 1 -> 1\n"
        "    if n > 5 then\n"
        '        panic("too big")\n'
        "    end if\n"
        "    return n\n"
        "end func\n"
        "\n"
        "func outer(n: Int) -> Int\n"
        "    example 9 -> 9\n"
        "    return inner(n)\n"
        "end func\n"
    )

    def test_the_message_has_no_doubled_prefix(self, tmp_path):
        path = tmp_path / "case.geno"
        path.write_text(self.SOURCE, encoding="utf-8")

        result = run_test_suite([path])

        harness = result.file_results[0].harness_result
        assert harness is not None
        (violation,) = harness.violations
        assert violation.kind == "example"
        assert violation.message == "Runtime error: too big"
        assert violation.location is not None
        assert (violation.location.line, violation.location.column) == (4, 9)
        assert violation.stack is not None
        assert [
            (frame.function, frame.location.line, frame.location.column)
            for frame in violation.stack.frames
            if frame.location is not None
        ] == [("<example>", 10, 5), ("outer", 11, 12), ("inner", 4, 9)]

    def test_json_violations_gain_location_and_stack(self, tmp_path):
        path = tmp_path / "case.geno"
        path.write_text(self.SOURCE, encoding="utf-8")

        payload = run_test_suite([path]).to_dict()

        (violation,) = payload["files"][0]["violations"]
        assert violation["message"] == "Runtime error: too big"
        assert violation["location"] == {
            "line": 4,
            "column": 9,
            "filename": str(path),
        }
        assert [frame["function"] for frame in violation["stack"]] == [
            "<example>",
            "outer",
            "inner",
        ]
        assert "stack_omitted" not in violation

    def test_json_shows_std_for_a_stdlib_frame(self, tmp_path):
        path = tmp_path / "case.geno"
        path.write_text(
            "import List\n"
            "\n"
            "func split(n: Int) -> Int\n"
            "    example 0 -> 0\n"
            "    return length(List.chunk([1, 2], n))\n"
            "end func\n",
            encoding="utf-8",
        )

        payload = run_test_suite([path]).to_dict()

        (violation,) = payload["files"][0]["violations"]
        assert violation["location"]["filename"] == "std/List.geno"
        assert [
            (frame["function"], frame["location"]["filename"])
            for frame in violation["stack"]
        ] == [
            ("<example>", str(path)),
            ("split", str(path)),
            ("List.chunk", "std/List.geno"),
        ]

    def test_a_mismatch_is_located_at_its_example(self, tmp_path):
        """A wrong result names the example clause that expected otherwise."""
        path = tmp_path / "case.geno"
        path.write_text(
            "func f(n: Int) -> Int\n    example 1 -> 3\n    return n\nend func\n",
            encoding="utf-8",
        )

        payload = run_test_suite([path]).to_dict()

        (violation,) = payload["files"][0]["violations"]
        assert set(violation) == {"kind", "function", "message", "location"}
        assert violation["location"] == {
            "line": 2,
            "column": 5,
            "filename": str(path),
        }

    def test_a_file_that_cannot_load_is_counted_and_labelled(self, tmp_path):
        """The summary counts a file that did not load; a lexer error says so."""
        path = tmp_path / "case.geno"
        path.write_text(
            "func f(n: Int) -> Bool\n    example 1 -> true\n"
            "    return n > 0 && n < 3\nend func\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 1
        assert "(Lexer Error: " in result.stdout
        assert "0 passed, 0 failed, 1 error, in " in result.stdout

    def test_text_shows_failures_without_verbose(self, tmp_path):
        """A failure prints its reason and example by default, not only with -v."""
        path = tmp_path / "case.geno"
        path.write_text(
            "func f(n: Int) -> Int\n    example 1 -> 3\n    return n\nend func\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 1
        assert "f: expected 3, got 1" in result.stdout
        assert f"at {path}:2:5" in result.stdout

    def test_a_contract_failure_keeps_its_kind(self, tmp_path):
        path = tmp_path / "case.geno"
        path.write_text(
            "func pos(n: Int) -> Int\n"
            "    requires n > 0\n"
            "    example 0 -> 0\n"
            "    return n\n"
            "end func\n",
            encoding="utf-8",
        )

        harness = run_test_suite([path]).file_results[0].harness_result
        assert harness is not None
        (violation,) = harness.violations
        assert violation.kind == "requires"
        assert violation.message == (
            "Runtime error: Precondition failed: pos(n: 0) requires n > 0"
        )
        assert violation.stack is not None
        assert [frame.function for frame in violation.stack.frames] == [
            "<example>",
            "pos",
        ]

    def test_verbose_text_shows_the_frames(self, tmp_path):
        path = tmp_path / "case.geno"
        path.write_text(self.SOURCE, encoding="utf-8")

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "-v", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 1
        lines = result.stdout.splitlines()
        index = next(
            i for i, line in enumerate(lines) if "Runtime error: too big" in line
        )
        assert lines[index].endswith("outer: Runtime error: too big")
        assert lines[index + 1].strip() == "Stack trace (most recent call last):"
        assert lines[index + 2].strip() == f"{path}:10:5 in <example>"
        assert lines[index + 3].strip() == f"{path}:11:12 in outer"
        assert lines[index + 4].strip() == f"{path}:4:9 in inner"


class TestTestBlockFailureReports:
    """Runtime failures in `test` blocks (proposal 0018).

    The message is `Runtime Error: <message>`, with no location prefix (and
    so no host path): 0.6 put `<file:line:col>: ` before a located failure's
    message (an index, key, division or contract failure), and that is the
    one existing value the proposal changes. The location and the stack,
    whose outermost frame is the `<test>` origin at the test body's call,
    travel in their own fields.
    """

    SOURCE = (
        "import List\n"
        "\n"
        "func inner(n: Int) -> Int\n"
        "    example 1 -> 1\n"
        "    if n > 3 then\n"
        '        panic("inner boom")\n'
        "    end if\n"
        "    return n\n"
        "end func\n"
        "\n"
        "func pos(n: Int) -> Int\n"
        "    requires n > 0\n"
        "    example 1 -> 1\n"
        "    return n\n"
        "end func\n"
        "\n"
        'test "a call panics"\n'
        "    assert inner(9) == 9\n"
        "end test\n"
        "\n"
        'test "a contract fails"\n'
        "    assert pos(0) == 0\n"
        "end test\n"
        "\n"
        'test "the library fails"\n'
        "    let parts = List.chunk([1, 2, 3], 0)\n"
        "    assert length(parts) == 1\n"
        "end test\n"
        "\n"
        'test "the body panics"\n'
        '    panic("direct")\n'
        "end test\n"
        "\n"
        "func pick(xs: List[Int], i: Int) -> Int\n"
        "    example [1], 0 -> 1\n"
        "    return xs[i]\n"
        "end func\n"
        "\n"
        'test "an index fails"\n'
        "    assert pick([1], 5) == 1\n"
        "end test\n"
    )

    def _violations(self, tmp_path):
        path = tmp_path / "blocks.geno"
        path.write_text(self.SOURCE, encoding="utf-8")
        payload = run_test_suite([path]).to_dict()
        return path, {v["function"]: v for v in payload["files"][0]["violations"]}

    @staticmethod
    def _frames(violation):
        return [
            (
                frame["function"],
                frame["location"]["filename"],
                frame["location"]["line"],
                frame["location"]["column"],
            )
            for frame in violation["stack"]
        ]

    def test_a_panic_in_a_call(self, tmp_path):
        path, violations = self._violations(tmp_path)
        violation = violations["a call panics"]
        assert violation["kind"] == "test"
        assert violation["message"] == "Runtime Error: inner boom"
        assert violation["location"] == {
            "line": 6,
            "column": 9,
            "filename": str(path),
        }
        assert self._frames(violation) == [
            ("<test>", str(path), 18, 12),
            ("inner", str(path), 6, 9),
        ]

    def test_a_contract_failure(self, tmp_path):
        path, violations = self._violations(tmp_path)
        violation = violations["a contract fails"]
        assert violation["message"] == (
            "Runtime Error: Precondition failed: pos(n: 0) requires n > 0"
        )
        assert self._frames(violation) == [
            ("<test>", str(path), 22, 12),
            ("pos", str(path), 12, 14),
        ]

    def test_a_located_failure_drops_the_0_6_location_prefix(self, tmp_path):
        """0.6 reported this index failure as
        `<path>:36:12: Runtime Error: Index 5 out of bounds ...`."""
        path, violations = self._violations(tmp_path)
        violation = violations["an index fails"]
        assert violation["message"] == (
            "Runtime Error: Index 5 out of bounds for list of length 1"
        )
        assert str(path) not in violation["message"]
        assert violation["location"] == {
            "line": 36,
            "column": 12,
            "filename": str(path),
        }
        assert self._frames(violation) == [
            ("<test>", str(path), 40, 12),
            ("pick", str(path), 36, 12),
        ]

    def test_a_library_failure_names_no_host_path(self, tmp_path):
        path, violations = self._violations(tmp_path)
        violation = violations["the library fails"]
        assert violation["message"] == (
            "Runtime Error: list_chunk: chunk size must be positive"
        )
        assert violation["location"]["filename"] == "std/List.geno"
        assert [frame[:2] for frame in self._frames(violation)] == [
            ("<test>", str(path)),
            ("List.chunk", "std/List.geno"),
        ]

    def test_a_panic_in_the_test_body_has_a_location_only(self, tmp_path):
        path, violations = self._violations(tmp_path)
        violation = violations["the body panics"]
        assert violation["message"] == "Runtime Error: direct"
        assert violation["location"] == {
            "line": 31,
            "column": 5,
            "filename": str(path),
        }
        assert "stack" not in violation

    def test_verbose_text_shows_the_message_once(self, tmp_path):
        path = tmp_path / "blocks.geno"
        path.write_text(self.SOURCE, encoding="utf-8")

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "-v", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 1
        lines = result.stdout.splitlines()
        index = next(i for i, line in enumerate(lines) if "a call panics" in line)
        assert lines[index].endswith("a call panics: Runtime Error: inner boom")
        assert lines[index + 1].strip() == "Stack trace (most recent call last):"
        assert lines[index + 2].strip() == f"{path}:18:12 in <test>"
        assert lines[index + 3].strip() == f"{path}:6:9 in inner"
        assert str(path) + ":6:9: Runtime Error" not in result.stdout

    def test_a_located_load_error_names_no_location(self, tmp_path, monkeypatch):
        """A file whose loading fails reports the message without its location."""
        path = tmp_path / "load.geno"
        path.write_text(
            "func f(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n",
            encoding="utf-8",
        )

        def _boom(self, program, modules=None, execute_main=True):
            raise GenoRuntimeError("at load", SourceLocation(3, 5, str(path)))

        monkeypatch.setattr("geno.interpreter.Interpreter.run", _boom)

        result = run_test_suite([path])

        assert result.file_results[0].error == "Runtime Error: at load"

    def test_a_located_project_load_error_names_no_location(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "geno.toml").write_text('entrypoint = "App"\nfiles = ["App"]\n')
        (tmp_path / "App.geno").write_text(
            '@untested("entry point")\nfunc main() -> Int\n  return 1\nend func\n'
        )

        def _boom(self, program, modules=None, execute_main=True):
            raise GenoRuntimeError(
                "boom", SourceLocation(2, 3, str(tmp_path / "App.geno"))
            )

        monkeypatch.setattr("geno.interpreter.Interpreter.run", _boom)

        result = run_project_test_suite(tmp_path)

        assert result.file_results[0].error == "Runtime Error: Runtime Error: boom"
