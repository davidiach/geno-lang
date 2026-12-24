"""
CLI Tests for Geno
==================

Tests for the command-line interface.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import TracebackType
from typing import Literal

import pytest

from geno.execution_limits import DEFAULT_INTERPRETER_MAX_STEPS
from geno.tests._script_runner import GENERATED_PROGRAM_TIMEOUT
from geno.tests.project_resolution_fixture_helpers import (
    write_dependency_collision_fixture,
)


def _write_circular_project(tmp_path):
    (tmp_path / "geno.toml").write_text('entrypoint = "A"\nfiles = ["A", "B"]\n')
    (tmp_path / "A.geno").write_text(
        "import B\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return b()\n"
        "end func\n"
    )
    (tmp_path / "B.geno").write_text(
        "import A\nfunc b() -> Int\n  example () -> 1\n  return 1\nend func\n"
    )


def _write_selfhost_cli_project(tmp_path):
    (tmp_path / "Main.geno").write_text(
        "import Util\n"
        '@untested("entry point")\n'
        "func main() -> Unit\n"
        "    print(to_string(add_one(41)))\n"
        "    return ()\n"
        "end func main\n"
    )
    (tmp_path / "Util.geno").write_text(
        "func add_one(x: Int) -> Int\n"
        "    example 1 -> 2\n"
        "    return x + 1\n"
        "end func add_one\n"
    )


def _write_selfhost_namespaced_builtin_project(tmp_path):
    (tmp_path / "Main.geno").write_text(
        "import Util\n"
        '@untested("entry point")\n'
        "func main() -> Unit\n"
        "    print(to_string(item_count()))\n"
        "    print(greeting())\n"
        "    return ()\n"
        "end func main\n"
    )
    (tmp_path / "Util.geno").write_text(
        "func item_count() -> Int\n"
        "    example () -> 3\n"
        "    return list_length([1, 2, 3])\n"
        "end func item_count\n"
        "\n"
        "func greeting() -> String\n"
        '    example () -> "HI,WORLD"\n'
        '    let updated: String = string_replace(text: "hi,geno", old: "geno", new: "world")\n'
        "    return string_to_upper(updated)\n"
        "end func greeting\n"
    )


class _ClosedTempGenoFile:
    """Minimal temp-file wrapper that never keeps the file open in test bodies."""

    def __init__(self) -> None:
        fd, self.name = tempfile.mkstemp(suffix=".geno")
        os.close(fd)

    def __enter__(self) -> "_ClosedTempGenoFile":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        return False

    def write(self, text: str) -> None:
        with open(self.name, "a", encoding="utf-8") as handle:
            handle.write(text)

    def flush(self) -> None:
        return None


def _closed_temp_geno() -> _ClosedTempGenoFile:
    return _ClosedTempGenoFile()


def _run_selfhost_cli(*args: str) -> subprocess.CompletedProcess[str]:
    repo_root = Path(__file__).resolve().parents[2]
    target = repo_root / "selfhost" / "Main.geno"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "geno",
            "run",
            "--unsafe",
            "--no-check-examples",
            "--cap",
            "env,fs,print",
            str(target),
            "--",
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestCliParserDispatch:
    def test_build_parser_parses_run_command_without_dispatch(self):
        import geno.__main__ as cli_main

        parser = cli_main.build_parser()
        args, extra = parser.parse_known_args(
            ["run", "--no-check-examples", "App.geno", "alpha"]
        )

        assert args.command == "run"
        assert args.file == "App.geno"
        assert args.no_check_examples is True
        assert extra == ["alpha"]

    def test_dispatch_args_routes_run_command(self, monkeypatch):
        import geno.__main__ as cli_main

        calls = []
        parser = cli_main.build_parser()
        args, extra = parser.parse_known_args(["run", "App.geno", "alpha", "beta"])

        def fake_run_file(*args, **kwargs):
            calls.append((args, kwargs))

        monkeypatch.setattr(cli_main, "run_file", fake_run_file)

        cli_main.dispatch_args(parser, args, extra)

        assert calls
        assert calls[0][0] == ("App.geno",)
        assert calls[0][1]["program_args"] == ["alpha", "beta"]


class TestGenoRun:
    """Test the 'geno run' command."""

    def test_run_simple_program(self):
        """Running a simple program should work."""
        with _closed_temp_geno() as f:
            f.write("""
func add(x: Int, y: Int) -> Int
    example 1, 2 -> 3
    return x + y
end func add

func main() -> Unit
    let result: Int = add(2, 3)
    print(result)
    return ()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
                assert "5" in result.stdout
                assert "--max-steps is ignored" not in result.stderr
            finally:
                os.unlink(f.name)

    def test_run_sync_main_containing_await(self, tmp_path):
        """A synchronous `main` that awaits runs on both execution lanes.

        The default lane compiles in the isolated worker, so it is the only
        cover for the entrypoint capture that `_prepare_process_run` emits.
        """
        source = tmp_path / "await_main.geno"
        source.write_text(
            "async func twice(x: Int) -> Int\n"
            "    return x * 2\n"
            "end func\n"
            "\n"
            '@untested("entry point")\n'
            "func main() -> Unit\n"
            "    print(await twice(21))\n"
            "    return ()\n"
            "end func main\n",
            encoding="utf-8",
        )

        for extra_args in ([], ["--unsafe"]):
            result = subprocess.run(
                [sys.executable, "-m", "geno", "run", *extra_args, str(source)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr
            assert "42" in result.stdout

    @pytest.mark.skipif(sys.platform != "darwin", reason="Darwin stability check")
    def test_run_simple_program_repeated_on_darwin(self):
        """Default CLI workers must have stable Darwin VM headroom."""
        for _attempt in range(3):
            self.test_run_simple_program()

    def test_run_compiled_async_main_awaits_result(self):
        """Compiled default run mode awaits async main in the process sandbox."""
        with _closed_temp_geno() as f:
            f.write("""
async func fetch() -> Int
    return 42
end func

async func main() -> Int
    return await fetch()
end func
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--no-check-examples",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                # An awaited `Int` is the exit status (spec 4.1.1). An
                # unawaited coroutine would instead be displayed and exit 0.
                assert result.returncode == 42, result.stderr
                assert result.stdout == ""
                assert "coroutine" not in result.stdout
                assert "coroutine" not in result.stderr
            finally:
                os.unlink(f.name)

    def test_run_with_syntax_error(self):
        """Running a program with syntax error should fail."""
        with _closed_temp_geno() as f:
            f.write("""
func broken -> Int
    return 1
end func
""")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
            finally:
                os.unlink(f.name)

    def test_run_nonexistent_file(self):
        """Running a nonexistent file should fail."""
        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "/nonexistent/file.geno"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode != 0

    def test_run_resolves_local_project_imports(self, tmp_path):
        app = tmp_path / "App.geno"
        app.write_text(
            "import Utils\n"
            '@untested("entry point")\n'
            "func main() -> Int\n"
            "    return triple(14)\n"
            "end func\n"
        )
        (tmp_path / "Utils.geno").write_text(
            "func triple(x: Int) -> Int\n"
            "    example 2 -> 6\n"
            "    return x * 3\n"
            "end func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        # `triple` resolved through the import, and its `Int` result is the
        # process status rather than a printed line (spec 4.1.1).
        assert result.returncode == 42, result.stderr

    def test_run_resolves_local_imports_for_legacy_direct_file_extensions(
        self, tmp_path
    ):
        app = tmp_path / "App.gen"
        app.write_text(
            "import Utils\n"
            '@untested("entry point")\n'
            "func main() -> Int\n"
            "    return triple(14)\n"
            "end func\n"
        )
        (tmp_path / "Utils.geno").write_text(
            "func triple(x: Int) -> Int\n"
            "    example 2 -> 6\n"
            "    return x * 3\n"
            "end func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 42, result.stderr

    def test_run_name_collision_reports_consistent_error(self, tmp_path):
        write_dependency_collision_fixture(tmp_path)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "collision" in result.stderr.lower()
        assert "Module name collision" in result.stderr
        assert "Utils" in result.stderr

    def test_run_circular_import_reports_consistent_error(self, tmp_path):
        _write_circular_project(tmp_path)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "Circular Import:" in result.stderr
        assert "Circular import detected" in result.stderr

    def test_run_selfhost_main_smoke(self):
        """The selfhost entrypoint should run successfully."""
        result = _run_selfhost_cli("demo")

        assert result.returncode == 0
        assert result.stderr == ""
        assert "=== Geno Self-Hosted Frontend + Interpreter ===" in result.stdout

    def test_run_selfhost_check_project_directory(self, tmp_path):
        _write_selfhost_cli_project(tmp_path)

        result = _run_selfhost_cli("check", str(tmp_path))

        assert result.returncode == 0
        assert result.stderr == ""
        assert f"{tmp_path}: ok" in result.stdout

    def test_run_selfhost_check_rejects_unterminated_block_comment(self, tmp_path):
        main_path = tmp_path / "Main.geno"
        main_path.write_text(
            "/* unterminated\nfunc main() -> Int\n    return 1\nend func main\n",
            encoding="utf-8",
        )

        result = _run_selfhost_cli("check", str(main_path))

        assert result.stderr == ""
        assert "Unterminated block comment" in result.stdout
        assert f"{main_path}: ok" not in result.stdout

    def test_run_selfhost_check_rejects_lambda_without_arrow(self, tmp_path):
        main_path = tmp_path / "Main.geno"
        main_path.write_text(
            "func main() -> Int\n"
            "    let f: (Int) -> Int = fn(x: Int) x + 1\n"
            "    return f(1)\n"
            "end func main\n",
            encoding="utf-8",
        )

        result = _run_selfhost_cli("check", str(main_path))

        assert result.stderr == ""
        assert "Expected '->' after lambda parameter list" in result.stdout
        assert f"{main_path}: ok" not in result.stdout

    def test_run_selfhost_check_rejects_mismatched_function_end_name(self, tmp_path):
        main_path = tmp_path / "Main.geno"
        main_path.write_text(
            "func foo() -> Int\n    example () -> 1\n    return 1\nend func bar\n",
            encoding="utf-8",
        )

        result = _run_selfhost_cli("check", str(main_path))

        assert result.stderr == ""
        assert "Function closing name 'bar' doesn't match 'foo'" in result.stdout
        assert f"{main_path}: ok" not in result.stdout

    def test_run_selfhost_check_accepts_untested_without_examples(self, tmp_path):
        main_path = tmp_path / "Main.geno"
        main_path.write_text(
            '@untested("skip")\nfunc helper() -> Int\n    return 1\nend func helper\n',
            encoding="utf-8",
        )

        result = _run_selfhost_cli("check", str(main_path))

        assert result.returncode == 0
        assert result.stderr == ""
        assert "must have at least one example clause" not in result.stdout
        assert f"{main_path}: ok" in result.stdout

    def test_run_selfhost_run_project_directory(self, tmp_path):
        _write_selfhost_cli_project(tmp_path)

        result = _run_selfhost_cli("run", str(tmp_path))

        assert result.returncode == 0
        assert result.stderr == ""
        assert "42" in result.stdout

    def test_run_selfhost_test_project_directory(self, tmp_path):
        _write_selfhost_cli_project(tmp_path)

        result = _run_selfhost_cli("test", str(tmp_path))

        assert result.returncode == 0
        assert result.stderr == ""
        assert f"{tmp_path}: ok" in result.stdout
        assert all(line.strip() != "42" for line in result.stdout.splitlines())

    def test_run_selfhost_project_with_namespaced_builtins(self, tmp_path):
        _write_selfhost_namespaced_builtin_project(tmp_path)

        result = _run_selfhost_cli("run", str(tmp_path))

        assert result.returncode == 0
        assert result.stderr == ""
        assert "3" in result.stdout
        assert "HI,WORLD" in result.stdout

    def test_run_selfhost_float_numeric_operations(self, tmp_path):
        (tmp_path / "Main.geno").write_text(
            '@untested("entry point")\n'
            "func main() -> Unit\n"
            "    print(to_string(1.5 + 2.5))\n"
            "    print(to_string(1 + 2.5))\n"
            "    print(to_string(5.5 % 2.0))\n"
            "    print(to_string(-1.5))\n"
            "    print(to_string(1.5 < 2.0))\n"
            "    print(to_string(2.0 >= 2))\n"
            "    return ()\n"
            "end func main\n",
            encoding="utf-8",
        )

        result = _run_selfhost_cli("run", str(tmp_path))

        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stderr == ""
        stdout_lines = [line.strip() for line in result.stdout.splitlines()]
        assert "4.0" in stdout_lines
        assert "3.5" in stdout_lines
        assert "1.5" in stdout_lines
        assert "-1.5" in stdout_lines
        assert stdout_lines.count("true") == 2

    def test_run_deeply_nested_chain_reports_clean_error(self, tmp_path):
        """H-08: non-JSON `geno run` must use the same clean deep-nesting
        boundary as check/compile, not a generic runtime error or traceback."""
        terms = " + ".join(["1"] * 400)
        source = tmp_path / "Main.geno"
        source.write_text(f"func main() -> Int\n  return {terms}\nend func\n")
        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", str(source)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 1
        assert "Traceback (most recent call last)" not in result.stderr
        assert "nesting is too deep" in result.stderr


class TestGenoRunCap:
    """Test explicit capability run modes and capability enforcement."""

    def test_compiled_mode_example_preflight_denies_nondefault_capability(self):
        """Default compiled run must not evaluate examples with ungated env access."""
        with _closed_temp_geno() as f:
            f.write("""
func probe() -> String
    example () -> env_get_or(name: "GENO_CODEX_SECRET_PROBE", default: "missing")
    return "not-the-secret"
end func probe

func main() -> Int
    return 0
end func main
""")
            f.flush()
            env = os.environ.copy()
            env["GENO_CODEX_SECRET_PROBE"] = "secret-from-example"
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    env=env,
                )
                combined = result.stdout + result.stderr
                assert result.returncode != 0
                assert "Capability denied" in combined
                assert "env_get_or" in combined
                assert "secret-from-example" not in combined
            finally:
                os.unlink(f.name)

    def test_cap_in_default_mode_runs_process_isolated(self):
        """Proposal 0013: a supported --cap grant runs in the isolated lane."""
        with _closed_temp_geno() as f:
            f.write("""
func main() -> Unit
    print("hello from cap test")
    return ()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--no-check-examples",
                        "--cap",
                        "print",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert result.returncode == 0, result.stderr
                assert result.stdout == "hello from cap test\n"
                assert result.stderr == ""
            finally:
                os.unlink(f.name)

    @pytest.mark.parametrize(
        ("capability", "reason"),
        [
            ("process", "programs it starts would run outside the sandbox"),
            (
                "serve",
                "a listener would outlive the run's wall-clock limit and "
                "buffered output",
            ),
        ],
    )
    def test_cap_process_and_serve_fail_fast_naming_unsafe(self, capability, reason):
        """--cap must not silently downgrade process isolation."""
        with _closed_temp_geno() as f:
            f.write("""
func main() -> Unit
    print("ESCAPED")
    return ()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--cap",
                        f"print,{capability}",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert result.returncode == 1
                assert result.stdout == ""
                assert result.stderr == (
                    f"Error: --cap {capability} is not available in the "
                    f"process-isolated run mode: {reason}. Use --unsafe --cap "
                    "... for trusted code.\n"
                )
            finally:
                os.unlink(f.name)

    def test_cap_refusals_are_reported_together_and_sorted(self):
        with _closed_temp_geno() as f:
            f.write("func main() -> Unit\n    return ()\nend func main\n")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--cap",
                        "serve",
                        "--cap",
                        "process,print",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert result.returncode == 1
                lines = result.stderr.splitlines()
                assert [line.split(" is ")[0] for line in lines] == [
                    "Error: --cap process",
                    "Error: --cap serve",
                ]
            finally:
                os.unlink(f.name)

    def test_unknown_cap_is_rejected_by_the_parser(self):
        with _closed_temp_geno() as f:
            f.write("func main() -> Unit\n    return ()\nend func main\n")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", "--cap", "regx", f.name],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert result.returncode == 2
                assert "Unknown capability 'regx'" in result.stderr
                assert "Did you mean 'regex'?" in result.stderr
            finally:
                os.unlink(f.name)

    @pytest.mark.parametrize(
        ("flags", "message"),
        [
            # --allow-env never grants env, so the grant must name it.
            (
                ["--cap", "print"],
                "Error: --allow-env requires an explicit --cap env grant in the "
                "process-isolated run mode\n",
            ),
            (
                [],
                "Error: --allow-env requires an explicit --cap env grant in the "
                "process-isolated run mode\n",
            ),
            # Only the isolated lane takes an environment allowlist.
            (
                ["--unsafe", "--cap", "env,print"],
                "Error: --allow-env only applies to the default process-isolated "
                "run mode.\n",
            ),
            (
                ["--json", "--cap", "env,print"],
                "Error: --allow-env only applies to the default process-isolated "
                "run mode.\n",
            ),
        ],
        ids=["without-cap-env", "without-cap", "unsafe", "json"],
    )
    def test_allow_env_is_refused_before_launch(self, tmp_path, flags, message):
        """Proposal 0013: invalid --allow-env combinations fail fast."""
        app = tmp_path / "main.geno"
        app.write_text(
            'func main() -> Unit\n    print("ESCAPED")\nend func\n', encoding="utf-8"
        )

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "run",
                *flags,
                "--allow-env",
                "HOME",
                str(app),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 1
        assert result.stdout == ""
        assert result.stderr == message

    @pytest.mark.parametrize("name", ["", "A=B"])
    def test_allow_env_rejects_invalid_names(self, tmp_path, name):
        app = tmp_path / "main.geno"
        app.write_text("func main() -> Unit\n    return ()\nend func\n")

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "run",
                "--cap",
                "env",
                "--allow-env",
                name,
                str(app),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 2
        assert "argument --allow-env:" in result.stderr

    def test_allow_env_rejects_invalid_names_from_the_api(self, tmp_path, capsys):
        from geno.cli.run import run_file

        app = tmp_path / "main.geno"
        app.write_text("func main() -> Unit\n    return ()\nend func\n")

        with pytest.raises(SystemExit) as excinfo:
            run_file(str(app), capabilities={"env"}, allow_env=["A\x00B"])

        assert excinfo.value.code == 1
        assert capsys.readouterr().err == (
            "Error: --allow-env 'A\\x00B' must not contain a NUL character\n"
        )

    def test_allow_env_is_repeatable_and_reaches_run_file(self, monkeypatch):
        import geno.__main__ as cli_main

        calls = []
        parser = cli_main.build_parser()
        args, extra = parser.parse_known_args(
            [
                "run",
                "--cap",
                "env",
                "--allow-env",
                "HOME",
                "--allow-env",
                "LANG",
                "App.geno",
            ]
        )
        monkeypatch.setattr(
            cli_main, "run_file", lambda *a, **kw: calls.append((a, kw))
        )

        cli_main.dispatch_args(parser, args, extra)

        assert calls[0][1]["allow_env"] == ["HOME", "LANG"]
        no_allow, no_extra = parser.parse_known_args(["run", "App.geno"])
        cli_main.dispatch_args(parser, no_allow, no_extra)
        assert calls[1][1]["allow_env"] is None

    def test_unsafe_cap_enforces_capabilities(self):
        """Explicit --unsafe keeps capability-gated interpreter behavior."""
        with _closed_temp_geno() as f:
            f.write("""
func main() -> Unit
    print("hello from cap test")
    return ()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--no-check-examples",
                        "--unsafe",
                        "--cap",
                        "print",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
                assert "hello from cap test" in result.stdout
                assert result.stderr == ""
            finally:
                os.unlink(f.name)

    def test_cap_denies_ungrated_capability(self):
        """--cap should deny builtins not in the granted set."""
        with _closed_temp_geno() as f:
            # Grant only 'print', but try to use fs_read_text (requires 'fs')
            f.write("""
@untested("tests capability denial")
func main() -> Unit
    let content: String = fs_read_text("nope.txt").unwrap()
    print(content)
    return ()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--no-check-examples",
                        "--unsafe",
                        "--cap",
                        "print",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert (
                    "Capability denied" in result.stderr
                    or "Capability denied" in result.stdout
                )
            finally:
                os.unlink(f.name)

    def test_unsafe_cap_preserves_cli_args_without_double_dash(self):
        """Explicit interpreter capability mode should honor parsed program args."""
        with _closed_temp_geno() as f:
            f.write("""
@untested("entry point")
func main() -> Unit
    print(join(cli_args(), ","))
    return ()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--no-check-examples",
                        "--unsafe",
                        "--cap",
                        "env,print",
                        f.name,
                        "alpha",
                        "beta",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
                assert "alpha,beta" in result.stdout
                assert result.stderr == ""
            finally:
                os.unlink(f.name)

    @pytest.mark.parametrize(
        ("argv", "program_args"),
        [
            (["App.geno", "--", "a", "--", "b"], ["a", "--", "b"]),
            (["App.geno", "--", "--"], ["--"]),
            (["App.geno", "--"], []),
            (["App.geno", "x", "--", "a"], ["a"]),
            (["--", "App.geno", "a"], ["a"]),
            (["App.geno", "a", "b"], ["a", "b"]),
            (["App.geno", "--", "--cap", "fs"], ["--cap", "fs"]),
        ],
    )
    def test_only_the_first_double_dash_ends_geno_options(
        self, monkeypatch, argv, program_args
    ):
        import geno.__main__ as cli_main

        calls = []
        monkeypatch.setattr(
            cli_main, "run_file", lambda *args, **kwargs: calls.append(kwargs)
        )
        cli_main.main(["run", *argv])
        assert calls[0]["program_args"] == program_args
        assert calls[0]["capabilities"] is None

    def test_output_the_terminal_cannot_encode_is_not_a_manifest_error(self, tmp_path):
        app = tmp_path / "App.geno"
        app.write_text(
            "func main() -> String\n    return from_char_code(233)\nend func\n"
        )
        for lane in ([], ["--unsafe"]):
            result = subprocess.run(
                [sys.executable, "-m", "geno", "run", *lane, str(app)],
                capture_output=True,
                text=True,
                timeout=30,
                env={**os.environ, "PYTHONIOENCODING": "ascii"},
            )
            assert result.returncode == 1
            assert result.stderr.startswith(
                "Error: cannot write the program's output: 'ascii' codec"
            ), result.stderr


class TestGenoRunResourceLimits:
    def test_run_resource_limit_flags_forwarded(self, tmp_path, monkeypatch):
        import geno.__main__ as cli_main
        from geno.__main__ import main

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 1\nend func\n")
        calls = []

        def fake_run_file(*args, **kwargs):
            calls.append((args, kwargs))

        monkeypatch.setattr(cli_main, "run_file", fake_run_file)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "geno",
                "run",
                "--max-recursion-depth",
                "77",
                "--max-output-length",
                "88",
                "--max-collection-size",
                "99",
                "--max-integer-bits",
                "111",
                "--max-memory-bytes",
                "0",
                "--max-cpu-time",
                "1.5",
                "--max-file-size-bytes",
                "222",
                "--max-total-write-bytes",
                "333",
                "--max-processes",
                "3",
                str(app),
            ],
        )

        main()

        assert calls
        kwargs = calls[0][1]
        assert kwargs["max_recursion_depth"] == 77
        assert kwargs["max_output_length"] == 88
        assert kwargs["max_collection_size"] == 99
        assert kwargs["max_integer_bits"] == 111
        assert kwargs["max_memory_bytes"] is None
        assert kwargs["max_cpu_time"] == 1.5
        assert kwargs["max_file_size_bytes"] == 222
        assert kwargs["max_total_write_bytes"] == 333
        assert kwargs["max_processes"] == 3

    def test_run_write_limit_flags_default_to_the_lane_default(
        self, tmp_path, monkeypatch
    ):
        # `None` lets the isolated lane choose: 0 without fs, 64 MiB with it.
        import geno.__main__ as cli_main
        from geno.__main__ import main

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 1\nend func\n")
        calls = []
        monkeypatch.setattr(
            cli_main, "run_file", lambda *args, **kwargs: calls.append(kwargs)
        )
        monkeypatch.setattr(sys, "argv", ["geno", "run", "--cap", "fs", str(app)])

        main()

        (kwargs,) = calls
        assert kwargs["max_file_size_bytes"] is None
        assert kwargs["max_total_write_bytes"] is None

    def test_run_phase_helpers_are_testable(self, tmp_path):
        import json

        from geno.api import RunResult, Timing
        from geno.cli.run import (
            _format_json_run_output,
            _resolve_run_program,
            _select_run_mode,
        )

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 7\nend func\n")

        resolved = _resolve_run_program(str(app), target="python-cli")
        output = _format_json_run_output(
            RunResult(
                ok=True,
                value=7,
                output="",
                timing=Timing(total_ms=1.234, lex_ms=0.1),
                steps_used=9,
            )
        )

        assert _select_run_mode(unsafe=False, json_output=False) == "process"
        assert _select_run_mode(unsafe=True, json_output=False) == "unsafe"
        assert _select_run_mode(unsafe=False, json_output=True) == "json"
        assert resolved.check_targets == ["python-cli"]
        assert json.loads(output)["timing"]["total_ms"] == 1.23
        assert json.loads(output)["steps_used"] == 9

    def test_process_only_limit_flags_rejected_outside_process_mode(self):
        with _closed_temp_geno() as f:
            f.write("func main() -> Int\n    return 1\nend func\n")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--unsafe",
                        "--max-processes",
                        "2",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert "--max-processes" in result.stderr
                assert "process-isolated" in result.stderr
            finally:
                os.unlink(f.name)

    def test_default_mode_does_not_resolve_source_in_parent(
        self, tmp_path, monkeypatch, capsys
    ):
        import geno.cli.run as run_command

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 7\nend func\n")

        def fail_if_parent_resolves(*_args, **_kwargs):
            raise AssertionError("parent attempted to resolve untrusted source")

        monkeypatch.setattr(
            run_command,
            "_resolve_run_program",
            fail_if_parent_resolves,
        )

        # Reaching the worker at all is the assertion; the status it sends
        # back is how the parent learns the program ran.
        assert run_command.run_file(str(app), check_examples=False) == 7
        assert capsys.readouterr().out == ""

    def test_timeout_covers_frontend_startup(self, tmp_path):
        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 7\nend func\n")

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "run",
                "--no-check-examples",
                "--timeout",
                "0.001",
                str(app),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "Limit Error:" in result.stderr
        assert "timed out" in result.stderr
        assert "Traceback (most recent call last)" not in result.stderr

    def test_frontend_diagnostics_do_not_leak_worker_tracebacks(self, tmp_path):
        app = tmp_path / "Broken.geno"
        app.write_text("func broken -> Int\n    return 1\nend func\n")

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "Parse" in result.stderr
        assert "Traceback (most recent call last)" not in result.stderr


class TestGenoRunJson:
    """Test the 'geno run --json' command."""

    def test_run_json_output(self):
        """Running with --json should produce valid JSON output."""
        import json

        with _closed_temp_geno() as f:
            f.write("""
func main() -> Int
    return 42
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", "--json", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 42
                data = json.loads(result.stdout)
                assert data["ok"] is True
                assert data["value"] == 42
                assert "timing" in data
                assert "diagnostics" in data
            finally:
                os.unlink(f.name)

    def test_run_json_error(self):
        """Running a broken program with --json should produce JSON with ok=false."""
        import json

        with _closed_temp_geno() as f:
            f.write("""
func main() -> Int
    return "not an int"
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", "--json", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                data = json.loads(result.stdout)
                assert data["ok"] is False
                assert len(data["diagnostics"]) > 0
            finally:
                os.unlink(f.name)

    def test_run_json_honors_collection_limit_flag(self):
        import json

        with _closed_temp_geno() as f:
            f.write("""
func main() -> List[Int]
    let xs: List[Int] = range(0, 256)
    return concat(xs, xs)
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--json",
                        "--max-collection-size",
                        "300",
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                data = json.loads(result.stdout)
                assert data["ok"] is False
                assert "size exceeds limit" in data["diagnostics"][0]["message"]
            finally:
                os.unlink(f.name)

    def test_run_json_missing_file_reports_clear_resolution_error(self):
        import json

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "--json", "/nonexistent/path.geno"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert result.stderr == ""
        data = json.loads(result.stdout)
        assert data["ok"] is False
        assert data["diagnostics"][0]["code"] == "E204"
        assert (
            data["diagnostics"][0]["message"]
            == "File not found: /nonexistent/path.geno"
        )

    @pytest.mark.parametrize(
        ("flag", "value", "message"),
        [
            ("--timeout", "-1", "RunConfig.timeout"),
            ("--max-steps", "0", "RunConfig.max_steps"),
        ],
    )
    def test_run_json_invalid_limits_report_structured_error(
        self, flag, value, message
    ):
        import json

        with _closed_temp_geno() as f:
            f.write("func main() -> Int\n    return 1\nend func\n")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--json",
                        flag,
                        value,
                        f.name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            finally:
                os.unlink(f.name)

        assert result.returncode != 0
        assert result.stderr == ""
        assert "Traceback" not in result.stdout
        data = json.loads(result.stdout)
        assert data["ok"] is False
        assert message in data["diagnostics"][0]["message"]

    def test_run_json_preserves_cli_args_without_double_dash(self):
        """JSON mode should honor parsed program args without an explicit '--'."""
        import json

        with _closed_temp_geno() as f:
            f.write("""
@untested("entry point")
func main() -> List[String]
    return cli_args()
end func main
""")
            f.flush()
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "geno",
                        "run",
                        "--json",
                        "--cap",
                        "env",
                        f.name,
                        "alpha",
                        "beta",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
                data = json.loads(result.stdout)
                assert data["ok"] is True
                assert data["value"] == ["alpha", "beta"]
            finally:
                os.unlink(f.name)

    def test_run_json_resolves_local_project_imports(self, tmp_path):
        import json

        app = tmp_path / "App.geno"
        app.write_text(
            "import Utils\nfunc main() -> Int\n    return triple(14)\nend func\n"
        )
        (tmp_path / "Utils.geno").write_text(
            "func triple(x: Int) -> Int\n"
            "    example 2 -> 6\n"
            "    return x * 3\n"
            "end func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "--json", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 42
        data = json.loads(result.stdout)
        assert data["ok"] is True
        assert data["value"] == 42

    def test_run_json_imported_type_error_uses_real_module_path(self, tmp_path):
        import json

        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App", "Utils"]\n'
        )
        utils = tmp_path / "Utils.geno"
        utils.write_text(
            '@untested("consistency fixture")\n'
            "func helper(x: Int) -> Int\n"
            '  return "oops"\n'
            "end func\n"
        )
        app = tmp_path / "App.geno"
        app.write_text(
            "import Utils\nfunc main() -> Int\n  return helper(1)\nend func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "--json", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert result.stderr == ""
        data = json.loads(result.stdout)
        assert data["ok"] is False
        assert data["diagnostics"][0]["location"]["filename"] == str(utils.resolve())


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows reports a closed pipe as EINVAL, not BrokenPipeError",
)
class TestClosedStdoutPipe:
    """A reader that is gone (``geno run app | head``) ends the CLI quietly."""

    _HELLO = 'func main() -> Unit with io\n    print("hello")\nend func\n'
    # `run --json` prints the failure envelope, then leaves through sys.exit(1).
    _TYPE_ERROR = 'func main() -> Int\n    return "not an int"\nend func\n'

    @pytest.mark.parametrize("buffered", [True, False], ids=["buffered", "unbuffered"])
    @pytest.mark.parametrize(
        ("command", "source"),
        [
            (["run", "--json", "--cap", "print"], _HELLO),
            (["run", "--json"], _TYPE_ERROR),
            (["run", "--unsafe", "--cap", "print"], _HELLO),
            (["check"], _HELLO),
        ],
        ids=["run-json", "run-json-exit", "run-text", "check"],
    )
    def test_closed_stdout_exits_without_traceback(
        self, tmp_path, command, source, buffered
    ):
        app = tmp_path / "app.geno"
        app.write_text(source)
        env = dict(os.environ)
        env.pop("PYTHONUNBUFFERED", None)
        if not buffered:
            env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "geno", *command, str(app)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert proc.stdout is not None
        # Close the read end before the CLI writes, so its first write to
        # stdout always fails with EPIPE whatever the output size or timing.
        proc.stdout.close()
        _, stderr = proc.communicate(timeout=GENERATED_PROGRAM_TIMEOUT)

        assert b"Traceback" not in stderr
        assert b"BrokenPipeError" not in stderr
        assert b"Exception ignored" not in stderr
        assert proc.returncode == 1


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
class TestFullStdoutDevice:
    """Output that cannot be written ends the CLI with one line and status 1."""

    _SOURCE = 'func main() -> Unit\n    print("hello")\nend func\n'

    @pytest.mark.parametrize("buffered", [True, False], ids=["buffered", "unbuffered"])
    @pytest.mark.parametrize(
        "command",
        [
            ["run"],
            ["run", "--unsafe"],
            ["run", "--json", "--cap", "print"],
            ["check"],
            ["test"],
        ],
        ids=lambda command: "-".join(command[:2]).replace("---", "-"),
    )
    def test_a_full_device_is_reported_once(self, tmp_path, command, buffered):
        app = tmp_path / "app.geno"
        app.write_text(self._SOURCE)
        self._assert_reported([*command, str(app)], buffered)

    @pytest.mark.parametrize("buffered", [True, False], ids=["buffered", "unbuffered"])
    @pytest.mark.parametrize(
        "args", [["--version"], ["--help"], ["constrain", "--help"]], ids=" ".join
    )
    def test_help_and_version_report_a_full_device(self, args, buffered):
        self._assert_reported(args, buffered)

    @staticmethod
    def _assert_reported(args, buffered):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        if not buffered:
            env["PYTHONUNBUFFERED"] = "1"
        with open("/dev/full", "wb") as full:
            result = subprocess.run(
                [sys.executable, "-m", "geno", *args],
                stdout=full,
                stderr=subprocess.PIPE,
                env=env,
                timeout=GENERATED_PROGRAM_TIMEOUT,
                check=False,
            )
        assert result.stderr == (
            b"Error: cannot write output: No space left on device\n"
        )
        assert result.returncode == 1


class TestGenoCheck:
    """Test the 'geno check' command."""

    def test_check_valid_program(self):
        """Checking a valid program should succeed."""
        with _closed_temp_geno() as f:
            f.write("""
func factorial(n: Int) -> Int
    requires n >= 0
    example 5 -> 120
    example 0 -> 1

    if n <= 1 then
        return 1
    else
        return n * factorial(n - 1)
    end if
end func factorial
""")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "check", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
            finally:
                os.unlink(f.name)

    def test_check_type_error(self):
        """Checking a program with type error should fail."""
        with _closed_temp_geno() as f:
            f.write("""
func bad(x: Int) -> String
    example 1 -> "hello"
    return x + 1
end func bad
""")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "check", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert (
                    "error" in result.stderr.lower() or "error" in result.stdout.lower()
                )
            finally:
                os.unlink(f.name)

    def test_check_deeply_nested_chain_reports_clean_error(self, tmp_path):
        """H-08: a valid but extremely deeply-nested expression must produce a
        clean error, not a raw Python RecursionError traceback."""
        terms = " + ".join(["1"] * 400)
        source = tmp_path / "Main.geno"
        source.write_text(f"func main() -> Int\n  return {terms}\nend func\n")
        result = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(source)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 1
        # Clean, actionable message — never a raw traceback.
        assert "Traceback (most recent call last)" not in result.stderr
        assert "nesting is too deep" in result.stderr

    def test_compile_deeply_nested_chain_reports_clean_error(self, tmp_path):
        """H-08: `geno compile` must also report deep nesting cleanly (the
        boundary handler is shared with check), not dump a raw traceback."""
        terms = " + ".join(["1"] * 400)
        source = tmp_path / "Main.geno"
        source.write_text(f"func main() -> Int\n  return {terms}\nend func\n")
        result = subprocess.run(
            [sys.executable, "-m", "geno", "compile", str(source)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 1
        assert "Traceback (most recent call last)" not in result.stderr
        assert "nesting is too deep" in result.stderr

    def test_check_accepts_documented_else_if_chain(self, tmp_path):
        source = tmp_path / "Main.geno"
        source.write_text(
            "func sign(x: Int) -> String\n"
            '    example 2 -> "positive"\n'
            '    example 0 -> "zero"\n'
            "    if x > 0 then\n"
            '        return "positive"\n'
            "    else if x == 0 then\n"
            '        return "zero"\n'
            "    else\n"
            '        return "negative"\n'
            "    end if\n"
            "end func sign\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(source)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0

    def test_check_resolves_local_project_imports(self, tmp_path):
        app = tmp_path / "App.geno"
        app.write_text(
            "import Types\nfunc main() -> Wrapper\n    return Wrapper(42)\nend func\n"
        )
        (tmp_path / "Types.geno").write_text("type Wrapper = Wrapper(value: Int)\n")

        result = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0


class TestGenoConstrain:
    """Test the 'geno constrain' command."""

    def test_constrain_validate_valid_prefix(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "constrain",
                "--validate",
                "func add(x: Int, y: Int) ->",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert result.stdout.strip() == "valid"

    def test_constrain_json_reads_from_stdin(self):
        import json

        result = subprocess.run(
            [sys.executable, "-m", "geno", "constrain", "--json"],
            input="func add(",
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["valid"] is True
        assert "func" in data["unclosed_blocks"]
        assert data["allowed_next"]["allow_identifier"] is True

    def test_constrain_accepts_a_prefix_that_ends_inside_a_string(self):
        import json

        prefix = 'func main() -> Unit\n    print("hel'
        for option, expected in (("--validate", "valid"), ("--json", None)):
            result = subprocess.run(
                [sys.executable, "-m", "geno", "constrain", option],
                input=prefix,
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert result.returncode == 0, result.stderr
            if expected is not None:
                assert result.stdout.strip() == expected
        data = json.loads(result.stdout)
        assert data["valid"] is True
        assert data["unclosed_blocks"] == ["func"]
        assert data["allowed_next"]["unfinished_token"] is True

    def test_constrain_invalid_prefix_returns_nonzero_json(self):
        import json

        result = subprocess.run(
            [sys.executable, "-m", "geno", "constrain", "--json", "end"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        data = json.loads(result.stdout)
        assert data["valid"] is False
        assert data["error"] is not None


class TestErrorSourceDisplay:
    """Error messages should include the source line and caret."""

    def test_type_error_shows_source_line(self):
        with _closed_temp_geno() as f:
            f.write('func main() -> Int\n    return "hello"\nend func\n')
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "check", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert 'return "hello"' in result.stderr
                assert "^" in result.stderr
            finally:
                os.unlink(f.name)

    def test_parse_error_shows_source_line(self):
        with _closed_temp_geno() as f:
            f.write("func main() -> Int\n    let = 5\nend func\n")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert "let = 5" in result.stderr
                assert "^" in result.stderr
            finally:
                os.unlink(f.name)


_NON_EXHAUSTIVE_SOURCE = """\
type Shape = Circle(radius: Float) | Rectangle(width: Float, height: Float) | Triangle(base: Float, height: Float)

func area(s: Shape) -> Float
    example Circle(1.0) -> 3.14159
    match s with
        | Circle(r) -> return 3.14159 * r * r
        | Rectangle(w, h) -> return w * h
    end match
end func
"""


class TestDiagnosticLabelPrintedOnce:
    """Each CLI diagnostic carries its phase label exactly once."""

    @pytest.mark.parametrize(
        "command",
        [("check",), ("run",), ("run", "--unsafe"), ("compile",)],
        ids=["check", "run", "run-unsafe", "compile"],
    )
    @pytest.mark.parametrize(
        ("source", "label", "message"),
        [
            (
                _NON_EXHAUSTIVE_SOURCE,
                "Type Error",
                "Non-exhaustive patterns: missing Triangle(<float>, <float>). "
                "Add an arm for each, as in '| Triangle(_, _) -> ...', "
                "or a catch-all '| _ -> ...'",
            ),
            (
                'let x = "abc\n',
                "Lexer Error",
                "Unterminated string literal: a string ends on its line. "
                'Write \\n for a line break, or use a """triple-quoted""" '
                "string for text over several lines",
            ),
            ("func f( -> Int\n", "Parse Error", "Expected parameter name"),
        ],
        ids=["type", "lexer", "parse"],
    )
    def test_label_appears_once(self, tmp_path, command, source, label, message):
        path = tmp_path / "shapes.geno"
        path.write_text(source)
        result = subprocess.run(
            [sys.executable, "-m", "geno", *command, str(path)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode != 0
        first_line = result.stderr.splitlines()[0]
        assert first_line.startswith(f"{label}: {path}:")
        assert first_line.endswith(f": {message}")
        assert result.stderr.count(label) == 1

    @pytest.mark.parametrize("command", [("check",), ("run",)])
    def test_each_of_several_type_errors_is_labelled_once(self, tmp_path, command):
        path = tmp_path / "multi.geno"
        path.write_text(
            'func f() -> Int\n  example () -> 1\n  return "a"\nend func\n'
            "func g() -> Int\n  example () -> 1\n  return true\nend func\n"
        )
        result = subprocess.run(
            [sys.executable, "-m", "geno", *command, str(path)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode != 0
        labelled = [line for line in result.stderr.splitlines() if "Type Error" in line]
        assert labelled == [
            f"Type Error: {path}:3:3: Return type mismatch: expected Int, got String",
            f"Type Error: {path}:7:3: Return type mismatch: expected Int, got Bool",
        ]

    def test_target_error_label_appears_once(self, tmp_path):
        path = tmp_path / "big.geno"
        path.write_text("func main() -> Int\n  return 9007199254740992\nend func\n")
        result = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(path), "--target", "node-cli"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode != 0
        assert result.stderr.startswith("Target Error (target: node-cli): ")
        assert result.stderr.count("Error") == 1

    def test_project_test_suite_type_error_label_appears_once(self, tmp_path):
        from geno.test_runner import run_project_test_suite

        (tmp_path / "geno.toml").write_text('entrypoint = "Main"\nfiles = ["Main"]\n')
        (tmp_path / "Main.geno").write_text(_NON_EXHAUSTIVE_SOURCE)
        suite = run_project_test_suite(tmp_path)
        [file_result] = suite.file_results
        assert file_result.error is not None
        assert file_result.error.startswith("Type Error: ")
        assert file_result.error.count("Type Error") == 1


class TestCheckSummaryPluralisation:
    """The `geno check` success summary pluralises its counts."""

    def test_single_definition_and_module(self, tmp_path):
        path = tmp_path / "one.geno"
        path.write_text("func f() -> Int\n  example () -> 1\n  return 1\nend func\n")
        result = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(path)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == "  1 definition, 1 module"

    def test_several_definitions_and_modules(self, tmp_path):
        (tmp_path / "geno.toml").write_text(
            'entrypoint = "Main"\nfiles = ["Main", "Util"]\n'
        )
        (tmp_path / "Main.geno").write_text(
            "import Util\n"
            '@untested("entry point")\n'
            "func main() -> Int\n  return one()\nend func\n"
        )
        (tmp_path / "Util.geno").write_text(
            "func one() -> Int\n  example () -> 1\n  return 1\nend func\n"
        )
        result = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(tmp_path / "Main.geno")],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        # The import counts as a definition too; only the nouns matter here.
        assert result.stdout.splitlines()[-1].endswith(" definitions, 2 modules")


class TestDidYouMean:
    """Error messages should include 'Did you mean?' suggestions."""

    def test_variable_typo_suggestion(self):
        with _closed_temp_geno() as f:
            f.write(
                "func main() -> Int\n    let count: Int = 10\n    return cont\nend func\n"
            )
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "check", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert "Did you mean 'count'?" in result.stderr
            finally:
                os.unlink(f.name)

    def test_constructor_typo_suggestion(self):
        with _closed_temp_geno() as f:
            f.write("func main() -> Option[Int]\n    return Sme(42)\nend func\n")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "check", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert "Did you mean 'Some'?" in result.stderr
            finally:
                os.unlink(f.name)

    def test_no_suggestion_when_no_match(self):
        with _closed_temp_geno() as f:
            f.write("func main() -> Int\n    return xyzzy\nend func\n")
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "check", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                assert "Did you mean" not in result.stderr
            finally:
                os.unlink(f.name)


def _run_geno_cli(
    *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", "run", *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


class TestRuntimeStackTrace:
    """Runtime errors should include a stack trace."""

    def test_stack_trace_shows_call_chain(self):
        src = (
            '@untested("t")\nfunc inner(x: Int) -> Int\n    return 10 / x\nend func\n'
            '@untested("t")\nfunc outer(x: Int) -> Int\n    return inner(x)\nend func\n'
            "func main() -> Int\n    return outer(0)\nend func\n"
        )
        with _closed_temp_geno() as f:
            f.write(src)
            f.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "run", "--unsafe", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode != 0
                # Reports name the resolved path, as compile errors do: on
                # Windows the temp directory can be an 8.3 short name
                # (RUNNER~1) that resolution expands.
                path = os.path.realpath(f.name)
                # Each frame is positioned inside its own function: the call
                # it was making, or the failure (proposal 0018).
                assert result.stderr == (
                    "Stack trace (most recent call last):\n"
                    f"  {path}:10:12 in main\n"
                    f"  {path}:7:12 in outer\n"
                    f"  {path}:3:12 in inner\n"
                    "      return 10 / x\n"
                    "             ^\n"
                    "Runtime Error: Division by zero: cannot compute 10 / 0\n"
                )
            finally:
                os.unlink(f.name)

    def test_unsafe_prints_the_proposal_reports(self, tmp_path: Path) -> None:
        from geno.tests.test_runtime_diagnostics import DEMO_PROGRAM, PANIC_PROGRAM

        panic = tmp_path / "panic.geno"
        panic.write_text(PANIC_PROGRAM, encoding="utf-8")
        demo = tmp_path / "demo.geno"
        demo.write_text(DEMO_PROGRAM, encoding="utf-8")

        panicked = _run_geno_cli("--unsafe", str(panic))
        failed = _run_geno_cli("--unsafe", str(demo))

        assert panicked.returncode == 1
        assert panicked.stderr == (
            "Stack trace (most recent call last):\n"
            f"  {panic}:15:12 in main\n"
            f"  {panic}:11:12 in scale\n"
            f"  {panic}:4:9 in check\n"
            '      panic("value too large")\n'
            "      ^\n"
            "Runtime Error: value too large\n"
        )
        assert failed.returncode == 1
        assert failed.stderr == (
            "Stack trace (most recent call last):\n"
            f"  {demo}:21:21 in main\n"
            f"  {demo}:15:14 in safe_div\n"
            "      requires b != 0\n"
            "               ^\n"
            "Runtime Error: Precondition failed: safe_div(a: 8, b: 0) "
            "requires b != 0\n"
        )

    def test_json_carries_location_stack_and_contract(self, tmp_path: Path) -> None:
        import json

        from geno.tests.test_runtime_diagnostics import DEMO_PROGRAM

        demo = tmp_path / "demo.geno"
        demo.write_text(DEMO_PROGRAM, encoding="utf-8")

        result = _run_geno_cli("--json", str(demo))

        assert result.returncode == 1
        (diagnostic,) = json.loads(result.stdout)["diagnostics"]

        def at(line: int, column: int) -> dict:
            return {"line": line, "column": column, "filename": str(demo)}

        assert diagnostic == {
            "code": "E499",
            "message": "Precondition failed: safe_div(a: 8, b: 0) requires b != 0",
            "severity": "error",
            "location": at(15, 14),
            "stack": [
                {"function": "main", "location": at(21, 21)},
                {"function": "safe_div", "location": at(15, 14)},
            ],
            "contract": {
                "clause": "requires",
                "reason": "false",
                "clause_index": 0,
                "function": "safe_div",
                "clause_text": "b != 0",
                "arguments": [
                    {"name": "a", "value": "8"},
                    {"name": "b", "value": "0"},
                ],
                "result": None,
            },
        }

    def test_host_traceback_follows_the_report(self, tmp_path: Path) -> None:
        from geno.tests.test_runtime_diagnostics import PANIC_PROGRAM

        panic = tmp_path / "panic.geno"
        panic.write_text(PANIC_PROGRAM, encoding="utf-8")
        env = {**os.environ, "GENO_TRACEBACK": "host"}

        unsafe = _run_geno_cli("--unsafe", str(panic), env=env)
        as_json = _run_geno_cli("--json", str(panic), env=env)

        report, _, host = unsafe.stderr.partition("Runtime Error: value too large\n")
        assert report.startswith("Stack trace (most recent call last):\n")
        assert host.startswith("Host traceback (GENO_TRACEBACK=host):\n")
        assert "Traceback (most recent call last):" in host
        assert "interpreter.py" in host
        # Envelopes never carry it.
        assert "Traceback" not in as_json.stdout + as_json.stderr


class TestGenoCompile:
    """Test the 'geno compile' command."""

    def test_compile_to_python(self):
        """Compiling to Python should produce valid Python code."""
        with _closed_temp_geno() as f:
            f.write("""
func double(x: Int) -> Int
    example 5 -> 10
    return x * 2
end func double
""")
            f.flush()
            outfile = f.name.replace(".geno", ".py")
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "compile", f.name, "-o", outfile],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
                assert os.path.exists(outfile)

                # Verify the output is valid Python
                with open(outfile) as out:
                    python_code = out.read()
                    # Should compile without errors
                    compile(python_code, outfile, "exec")
            finally:
                os.unlink(f.name)
                if os.path.exists(outfile):
                    os.unlink(outfile)

    def test_compile_name_collision_reports_consistent_error(self, tmp_path):
        write_dependency_collision_fixture(tmp_path)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "compile", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "collision" in result.stderr.lower()
        assert "Module name collision" in result.stderr
        assert "Utils" in result.stderr

    def test_compile_explicit_js_esm_uses_requested_file_exports(self, tmp_path):
        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App", "Good"]\n',
            encoding="utf-8",
        )
        (tmp_path / "App.geno").write_text(
            "func app_value() -> Int\n  example () -> 1\n  return 1\nend func\n",
            encoding="utf-8",
        )
        good_file = tmp_path / "Good.geno"
        good_file.write_text(
            "func good_value() -> Int\n  example () -> 7\n  return 7\nend func\n",
            encoding="utf-8",
        )
        outfile = tmp_path / "good.js"

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "compile",
                str(good_file),
                "--target",
                "js",
                "--esm",
                "-o",
                str(outfile),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0, result.stderr
        js_code = outfile.read_text(encoding="utf-8")
        dts = outfile.with_suffix(".d.ts").read_text(encoding="utf-8")
        assert "export { good_value }" in js_code
        assert "app_value" not in js_code
        assert "good_value" in dts
        assert "app_value" not in dts

    def test_compile_selfhost_main_python_runs(self, tmp_path):
        """Compiled selfhost Python should execute successfully."""
        repo_root = Path(__file__).resolve().parents[2]
        target = repo_root / "selfhost" / "Main.geno"
        outfile = tmp_path / "selfhost_main.py"

        compile_result = subprocess.run(
            [sys.executable, "-m", "geno", "compile", str(target), "-o", str(outfile)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert compile_result.returncode == 0
        assert outfile.exists()

        run_result = subprocess.run(
            [sys.executable, str(outfile), "--cap", "env,print", "--", "demo"],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert run_result.returncode == 0
        assert "=== Geno Self-Hosted Frontend + Interpreter ===" in run_result.stdout
        assert "=== Pipeline complete ===" in run_result.stdout

    def test_compile_geno_mark_python_escapes_html_attributes(self, tmp_path):
        """Compiled geno-mark Python should escape quotes in HTML attributes."""
        repo_root = Path(__file__).resolve().parents[2]
        app_dir = repo_root / "examples" / "apps" / "geno-mark"
        if not (app_dir / "Main.geno").exists():
            pytest.skip("geno-mark example not found")

        input_md = tmp_path / "input.md"
        input_md.write_text('# bad"id\n\n[go](a"b)\n', encoding="utf-8", newline="\r\n")
        outfile = tmp_path / "geno_mark.py"

        compile_result = subprocess.run(
            [sys.executable, "-m", "geno", "compile", str(app_dir), "-o", str(outfile)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert compile_result.returncode == 0, compile_result.stderr

        run_result = subprocess.run(
            [
                sys.executable,
                str(outfile),
                "--cap",
                "env,print,fs",
                "--",
                str(input_md),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert run_result.returncode == 0, run_result.stderr
        assert '<a href="#bad&quot;id">bad"id</a>' in run_result.stdout
        assert '<h1 id="bad&quot;id">bad"id</h1>' in run_result.stdout
        assert '<a href="a&quot;b">go</a>' in run_result.stdout

    def test_compile_geno_mark_js_escapes_html_attributes(self, tmp_path):
        """Compiled geno-mark JS should escape quotes in HTML attributes."""
        repo_root = Path(__file__).resolve().parents[2]
        app_dir = repo_root / "examples" / "apps" / "geno-mark"
        if not (app_dir / "Main.geno").exists():
            pytest.skip("geno-mark example not found")

        input_md = tmp_path / "input.md"
        input_md.write_text('# bad"id\n\n[go](a"b)\n', encoding="utf-8", newline="\r\n")
        outfile = tmp_path / "geno_mark.js"

        compile_result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "compile",
                str(app_dir),
                "--target",
                "js",
                "-o",
                str(outfile),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert compile_result.returncode == 0, compile_result.stderr

        run_result = subprocess.run(
            [
                "node",
                str(outfile),
                "--cap",
                "env,print,fs",
                "--",
                str(input_md),
            ],
            capture_output=True,
            text=True,
            timeout=GENERATED_PROGRAM_TIMEOUT,
        )
        assert run_result.returncode == 0, run_result.stderr
        assert '<a href="#bad&quot;id">bad"id</a>' in run_result.stdout
        assert '<h1 id="bad&quot;id">bad"id</h1>' in run_result.stdout
        assert '<a href="a&quot;b">go</a>' in run_result.stdout


class TestGenoBuild:
    """Test the 'geno build' command."""

    def test_build_name_collision_reports_consistent_error(self, tmp_path):
        write_dependency_collision_fixture(tmp_path)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "build", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "collision" in result.stderr.lower()
        assert "Module name collision" in result.stderr
        assert "Utils" in result.stderr

    def test_build_malformed_manifest_reports_clean_error(self, tmp_path):
        """M-07: `geno build` on a malformed geno.toml must not dump a raw
        TOMLDecodeError traceback."""
        (tmp_path / "geno.toml").write_text('entrypoint = "Main"\nfiles = [\n')
        (tmp_path / "Main.geno").write_text(
            "func main() -> Int\n  return 0\nend func\n"
        )
        result = subprocess.run(
            [sys.executable, "-m", "geno", "build", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 1
        assert "Traceback (most recent call last)" not in result.stderr
        assert "Error" in result.stderr

    def test_build_deeply_nested_chain_reports_clean_error(self, tmp_path):
        """H-08: `geno build` also walks/type-checks ASTs and should report
        pathological nesting cleanly."""
        terms = " + ".join(["1"] * 400)
        source = tmp_path / "Main.geno"
        source.write_text(f"func main() -> Int\n  return {terms}\nend func\n")
        result = subprocess.run(
            [sys.executable, "-m", "geno", "build", str(source), "--single-file"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 1
        assert "Traceback (most recent call last)" not in result.stderr
        assert "nesting is too deep" in result.stderr


class TestGenoTestJson:
    """Test the 'geno test --json' command."""

    def test_test_json_project_name_collision_returns_structured_error(self, tmp_path):
        import json

        write_dependency_collision_fixture(tmp_path)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--json", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert result.stderr == ""
        data = json.loads(result.stdout)
        assert data["success"] is False
        assert data["errors"] == 1
        assert data["files"][0]["path"] == str(tmp_path)
        assert "Project Error:" in data["files"][0]["error"]
        assert "Module name collision" in data["files"][0]["error"]

    def test_test_json_missing_target_returns_structured_error(self):
        import json

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--json", "/nonexistent/path.geno"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert result.stderr == ""
        data = json.loads(result.stdout)
        assert data["success"] is False
        assert data["errors"] == 1
        assert data["files"][0]["path"] == "/nonexistent/path.geno"
        assert "not found" in data["files"][0]["error"]

    def test_test_json_accepts_legacy_gen_direct_file(self, tmp_path):
        import json

        app = tmp_path / "App.gen"
        app.write_text(
            "func double(x: Int) -> Int\n  example 2 -> 4\n  return x * 2\nend func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--json", str(app)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["success"] is True
        assert data["passed"] == 1

    def test_test_json_manifest_file_targets_requested_file(self, tmp_path):
        import json

        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App", "Helper", "Scratch"]\n'
        )
        (tmp_path / "App.geno").write_text(
            '@untested("bad entry")\nfunc main() -> Int\n  return "oops"\nend func\n'
        )
        (tmp_path / "Helper.geno").write_text(
            "func bump(x: Int) -> Int\n  example 1 -> 2\n  return x + 1\nend func\n"
        )
        scratch = tmp_path / "Scratch.geno"
        scratch.write_text(
            "import Helper\n"
            "func scratch() -> Int\n"
            "  example () -> 2\n"
            "  return bump(1)\n"
            "end func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--json", str(scratch)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert data["success"] is True
        assert data["passed"] == 2
        assert {Path(item["path"]).name for item in data["files"]} == {
            "Helper.geno",
            "Scratch.geno",
        }

    def test_test_json_max_steps_bounds_test_blocks(self, tmp_path):
        import json

        test_file = tmp_path / "loop.geno"
        test_file.write_text(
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

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "test",
                "--json",
                "--max-steps",
                "20",
                str(test_file),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        data = json.loads(result.stdout)
        assert data["failed"] == 1
        assert "Step limit exceeded" in data["files"][0]["violations"][0]["message"]

    # A function whose `ensures` is false for negative inputs: plain `geno
    # test` must report it exactly as before property checks existed.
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

    @pytest.mark.parametrize(
        ("argv", "error"),
        [
            ([], "No .geno files found in '.'"),
            (["--backend", "all"], "No .geno files found in '.'"),
            (["--watch"], "Error: --json cannot be combined with --watch"),
        ],
    )
    def test_nothing_run_is_still_a_json_report(
        self, tmp_path, monkeypatch, capsys, argv, error
    ):
        import json

        monkeypatch.chdir(tmp_path)
        assert _exit_status(["test", "--json", *argv, "."]) == 1
        captured = capsys.readouterr()
        report = json.loads(captured.out)
        assert captured.err == ""
        assert not report["success"]
        assert report["files"][0]["error"] == error

        if "--watch" not in argv:
            assert _exit_status(["test", *argv, "."]) == 1
            assert capsys.readouterr().err == f"{error}\n"

    def test_plain_geno_test_output_is_unchanged_by_property_checks(self, tmp_path):
        import re

        (tmp_path / "abs.geno").write_text(self._ABS_BUG)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "abs.geno"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0
        assert result.stderr == ""
        assert re.fullmatch(
            r"  PASS  abs\.geno \(1/1\)( \d+ms| \d+\.\d\ds)?\n"
            r"\n"
            r"1 passed, 0 failed, in \d+\.\d\ds\n",
            result.stdout,
        ), result.stdout

    def test_plain_geno_test_json_is_unchanged_by_property_checks(self, tmp_path):
        import json

        (tmp_path / "abs.geno").write_text(self._ABS_BUG)

        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--json", "abs.geno"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert isinstance(data["files"][0].pop("elapsed_ms"), float)
        assert data == {
            "files": [
                {
                    "path": "abs.geno",
                    "total": 1,
                    "passed": 1,
                    "failed": 0,
                    "untested": [],
                    "violations": [],
                }
            ],
            "total": 1,
            "passed": 1,
            "failed": 0,
            "errors": 0,
            "untested": 0,
            "success": True,
        }
        # Byte layout: the same `indent=2` dump, with no trailing keys.
        assert result.stdout.endswith('  "success": true\n}\n')


class TestGenoHelp:
    """Test help and version commands."""

    def test_run_help_shows_default_step_budget(self):
        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert f"default: {DEFAULT_INTERPRETER_MAX_STEPS}" in result.stdout
        assert "default: unlimited" not in result.stdout

    def test_help(self):
        """--help should show usage information."""
        result = subprocess.run(
            [sys.executable, "-m", "geno", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0
        assert "usage" in result.stdout.lower() or "geno" in result.stdout.lower()

    def test_test_help_clarifies_target_execution_model(self):
        """`geno test --target` should not look like a backend selector."""
        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert "Typecheck availability" in result.stdout
        assert "interpreter" in result.stdout
        assert "--timeout" in result.stdout
        assert "--max-steps" in result.stdout

    def test_test_help_lists_the_property_flags(self):
        """Proposal 0017: `--properties`, `--trials N` and `--seed S`."""
        result = subprocess.run(
            [sys.executable, "-m", "geno", "test", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        help_text = " ".join(result.stdout.split())
        assert "Typecheck availability" in help_text
        assert "--properties" in help_text
        assert "--trials N" in help_text
        assert "--seed S" in help_text
        assert "experimental" in help_text
        assert "default: 100" in help_text
        assert "1-10000" in help_text

    def test_run_help_lists_the_isolated_lane_capabilities(self):
        """Proposal 0013: --cap help comes from the lane's own rules."""
        from geno.capabilities import (
            ISOLATED_RUN_CAPABILITIES,
            ISOLATED_RUN_WINDOWS_UNAVAILABLE,
            isolated_run_cap_help,
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0

        def normalized(text: str) -> str:
            # argparse may wrap at a hyphen, leaving "process- isolated".
            return " ".join(text.split()).replace("- ", "-")

        help_text = normalized(result.stdout)
        assert normalized(isolated_run_cap_help()) in help_text
        assert ", ".join(sorted(ISOLATED_RUN_CAPABILITIES)) in isolated_run_cap_help()
        # The lane refuses http before launch on Windows (proposal 0013's
        # HTTP gate), so the help must not claim it everywhere.
        not_on_windows = ", ".join(
            sorted(ISOLATED_RUN_CAPABILITIES & ISOLATED_RUN_WINDOWS_UNAVAILABLE)
        )
        assert "http" in not_on_windows
        assert f"({not_on_windows} not yet on Windows)" in help_text
        assert "Requires --unsafe or --json" not in help_text
        assert "--allow-env NAME" in help_text

    def test_run_help_lists_resource_limit_flags(self):
        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert "--max-collection-size" in result.stdout
        assert "--max-integer-bits" in result.stdout
        assert "--max-memory-bytes" in result.stdout
        assert "--max-cpu-time" in result.stdout
        assert "--max-file-size-bytes" in result.stdout
        assert "--max-total-write-bytes" in result.stdout
        assert "--max-processes" in result.stdout

    def test_version(self):
        """--version should print the version string."""
        result = subprocess.run(
            [sys.executable, "-m", "geno", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0
        assert "geno" in result.stdout.lower()
        # Version should be present in output
        from geno import __version__

        assert __version__ in result.stdout

    def test_no_args_shows_repl_or_help(self):
        """Running without args should start REPL or show help."""
        # Just verify it doesn't crash - REPL would hang so we timeout quickly
        result = subprocess.run(
            [sys.executable, "-m", "geno", "--help"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        # Should at least not crash
        assert result.returncode == 0


class TestGenoInit:
    """Test the 'geno init' command."""

    def test_init_rejects_hidden_legacy_app_template(self, tmp_path):
        repo_root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "init",
                str(tmp_path / "demo"),
                "--template",
                "app",
            ],
            capture_output=True,
            text=True,
            cwd=repo_root,
            timeout=10,
        )

        assert result.returncode != 0
        assert "invalid choice" in result.stderr
        assert "app" in result.stderr


class TestReferenceApps:
    """Smoke tests for release-gated reference apps."""

    def test_node_cli_reference_app_matches_golden_output(self):
        node = shutil.which("node")
        if node is None:
            pytest.skip("Node.js not available")
        assert node is not None

        repo_root = Path(__file__).resolve().parents[2]
        app_dir = repo_root / "examples" / "apps" / "geno-log"
        expected = (app_dir / "expected.out").read_text(encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "geno-log.js"
            compile_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "geno",
                    "compile",
                    str(app_dir),
                    "--target",
                    "js",
                    "-o",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
                cwd=repo_root,
                timeout=15,
            )
            assert compile_result.returncode == 0, compile_result.stderr

            node_result = subprocess.run(
                [node, str(out_path)],
                capture_output=True,
                text=True,
                cwd=repo_root,
                timeout=GENERATED_PROGRAM_TIMEOUT,
            )
            assert node_result.returncode == 0, node_result.stderr
            assert node_result.stdout == expected


class TestPythonVersionCheck:
    """Test that the CLI rejects unsupported Python versions."""

    def test_check_rejects_old_python(self, monkeypatch):
        from geno.__main__ import _check_python_version

        monkeypatch.setattr(sys, "version_info", (3, 8, 0, "final", 0))
        with pytest.raises(SystemExit):
            _check_python_version()

    def test_check_rejects_too_new_python(self, monkeypatch):
        from geno.__main__ import _check_python_version

        monkeypatch.setattr(sys, "version_info", (3, 14, 0, "final", 0))
        with pytest.raises(SystemExit):
            _check_python_version()

    def test_check_accepts_supported_python(self, monkeypatch):
        from geno.__main__ import _check_python_version

        for minor in (10, 11, 12, 13):
            monkeypatch.setattr(sys, "version_info", (3, minor, 0, "final", 0))
            _check_python_version()  # should not raise

    def test_run_json_unsupported_python_returns_structured_error(
        self, monkeypatch, capsys
    ):
        import json

        from geno.__main__ import main

        monkeypatch.setattr(sys, "version_info", (3, 14, 0, "final", 0))
        monkeypatch.setattr(
            sys,
            "argv",
            ["geno", "run", "--json", "example.geno"],
        )

        with pytest.raises(SystemExit) as exc:
            main()

        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert captured.err == ""
        data = json.loads(captured.out)
        assert data["ok"] is False
        assert data["diagnostics"][0]["message"].startswith(
            "Geno requires Python 3.10-3.13"
        )

    def test_help_still_works_on_unsupported_python(self, monkeypatch, capsys):
        from geno.__main__ import main

        monkeypatch.setattr(sys, "version_info", (3, 14, 0, "final", 0))
        monkeypatch.setattr(sys, "argv", ["geno", "--help"])

        with pytest.raises(SystemExit) as exc:
            main()

        assert exc.value.code == 0
        captured = capsys.readouterr()
        assert "usage:" in captured.out
        assert captured.err == ""


class TestMainCompatExports:
    """Back-compat imports from geno.__main__ should remain available."""

    def test_legacy_helper_exports_still_exist(self):
        import geno.__main__ as cli_main

        for name in (
            "_emit_unsupported_python_error",
            "_format_source_snippet",
            "_print_error",
            "_print_runtime_error",
            "_resolve_doc_modules",
            "_print_test_results",
            "_run_test_suite_once",
            "_run_tests_watch",
            "_snapshot_watch_mtimes",
        ):
            assert hasattr(cli_main, name), f"missing compatibility export: {name}"


class TestGenoBundle:
    """Test the 'geno bundle' command, including path traversal protection."""

    def _make_toml(self, tmp_path, file_list, entrypoint="Main"):
        """Write a geno.toml and return its path."""
        import pathlib

        toml_path = pathlib.Path(tmp_path) / "geno.toml"
        files_str = ", ".join(f'"{f}"' for f in file_list)
        toml_path.write_text(
            f'entrypoint = "{entrypoint}"\nfiles = [{files_str}]\n',
            encoding="utf-8",
        )
        return str(toml_path)

    def test_bundle_path_traversal_rejected(self):
        """Bundle must reject file paths that escape the project directory."""
        with tempfile.TemporaryDirectory() as tmp:
            # Create a target file outside the project dir
            import pathlib

            outside = pathlib.Path(tmp) / "outside.txt"
            outside.write_text("secret", encoding="utf-8")

            proj = pathlib.Path(tmp) / "project"
            proj.mkdir()

            toml = proj / "geno.toml"
            toml.write_text(
                'entrypoint = "Main"\nfiles = ["../outside.txt"]\n',
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, "-m", "geno", "bundle", "--config", str(toml)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert result.returncode != 0
            assert (
                "escapes" in result.stderr.lower() or "escape" in result.stderr.lower()
            )

    def test_bundle_normal_files_accepted(self):
        """Bundle should succeed for files within the project directory."""
        with tempfile.TemporaryDirectory() as tmp:
            import pathlib

            proj = pathlib.Path(tmp) / "project"
            proj.mkdir()

            src = proj / "Main.geno"
            src.write_text(
                "func main() -> Unit\n    return ()\nend func main\n",
                encoding="utf-8",
            )

            toml = proj / "geno.toml"
            toml.write_text(
                'entrypoint = "Main"\nfiles = ["Main.geno"]\n',
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, "-m", "geno", "bundle", "--config", str(toml)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert result.returncode == 0

    def test_bundle_rejects_an_import_of_a_missing_module(self, tmp_path):
        """The artifact would lack the module, so nothing is written."""
        (tmp_path / "geno.toml").write_text('entrypoint = "Main"\n')
        main = tmp_path / "Main.geno"
        main.write_text(
            "import Nope\nfunc main() -> Int\n    return Nope.f()\nend func\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "geno", "bundle", "-o", "bundle.json"],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=tmp_path,
        )

        assert result.returncode == 1
        assert f"Type Error: {main}:1:1: Unknown module: 'Nope'" in result.stderr
        assert not (tmp_path / "bundle.json").exists()

    def test_bundle_invalid_manifest_field_type_is_rejected(self):
        """Bundle should use shared manifest validation for known fields."""
        with tempfile.TemporaryDirectory() as tmp:
            import pathlib

            proj = pathlib.Path(tmp) / "project"
            proj.mkdir()

            toml = proj / "geno.toml"
            toml.write_text('entrypoint = "Main"\nfiles = "Main"\n', encoding="utf-8")

            result = subprocess.run(
                [sys.executable, "-m", "geno", "bundle", "--config", str(toml)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert result.returncode != 0
            assert "files" in result.stderr
            assert "list of strings" in result.stderr
            assert "Main.geno" not in result.stderr


MAIN_SOURCE = "func main() -> Int\n    return 0\nend func\n"


def _exit_status(argv):
    """The status ``geno argv`` exits with, run in this process."""
    from geno.__main__ import main

    try:
        return main(argv)
    except SystemExit as error:
        return error.code


def test_build_reports_a_type_error_as_compile_does(tmp_path):
    (tmp_path / "Main.geno").write_text(
        'func main() -> Unit\n    let x: Int = "a"\n    print(x)\nend func\n'
    )
    compiled, built = (
        subprocess.run(
            [sys.executable, "-m", "geno", command, "Main.geno"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        for command in ("compile", "build")
    )
    assert (built.returncode, built.stderr) == (1, compiled.stderr)
    assert built.stderr.count("Type Error:") == 1


class TestOutputPaths:
    """What ``-o`` may name, and where the files go."""

    @pytest.mark.parametrize(
        "command",
        [
            ["compile", "Main.geno"],
            ["compile", ".", "--target", "js", "--source-map"],
            ["build", ".", "--single-file"],
            ["bundle"],
            ["doc", "."],
        ],
        ids=lambda argv: " ".join(argv),
    )
    def test_refuses_to_overwrite_a_source(
        self, tmp_path, monkeypatch, capsys, command
    ):
        monkeypatch.chdir(tmp_path)
        files = {
            "geno.toml": 'entrypoint = "Main"\n',
            "geno.lock": "",
            "Main.geno": f"import Util\n{MAIN_SOURCE}",
            "Util.geno": "func one() -> Int\n  example () -> 1\n  return 1\nend func\n",
        }
        for name, source in files.items():
            Path(name).write_text(source)
        Path("link.out").symlink_to("Main.geno")

        for output in [*files, "link.out", "./Util.geno"]:
            assert _exit_status([*command, "-o", output]) == 1
            assert f"refusing to overwrite {output}" in capsys.readouterr().err

        assert {name: Path(name).read_text() for name in files} == files
        assert sorted(os.listdir()) == sorted([*files, "link.out"])
        # Nothing else changes: another path works, twice.
        for _ in range(2):
            assert not _exit_status([*command, "-o", "out.txt"])

    def test_refuses_to_overwrite_an_input_without_the_geno_suffix(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.chdir(tmp_path)
        Path("app.toml").write_text('entrypoint = "Main"\n')
        Path("Main.geno").write_text(MAIN_SOURCE)

        assert _exit_status(["bundle", "--config", "app.toml", "-o", "app.toml"]) == 1
        assert "refusing to overwrite app.toml" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("output", "declarations"),
        [
            ("node.js/app.js", "node.js/app.d.ts"),
            ("node.js/app.mjs", "node.js/app.d.mts"),
            ("node.js/app.cjs", "node.js/app.d.cts"),
            ("node.js/app.json", "node.js/app.json.d.ts"),
            ("node.js/app", "node.js/app.d.ts"),
        ],
    )
    def test_declarations_go_next_to_the_output(
        self, tmp_path, monkeypatch, output, declarations
    ):
        monkeypatch.chdir(tmp_path)
        Path("node.js").mkdir()
        Path("Main.geno").write_text(MAIN_SOURCE)

        assert not _exit_status(
            ["compile", "Main.geno", "--target", "js", "-o", output]
        )
        assert {f"node.js/{name}" for name in os.listdir("node.js")} == {
            output,
            declarations,
        }

    @pytest.mark.parametrize("output", ["taken", "taken/dist"])
    def test_build_reports_an_unusable_output_directory(
        self, tmp_path, monkeypatch, capsys, output
    ):
        monkeypatch.chdir(tmp_path)
        Path("Main.geno").write_text(MAIN_SOURCE)
        Path("taken").write_text("")

        assert _exit_status(["build", "Main.geno", "-o", output]) == 1
        error = capsys.readouterr().err
        assert error.startswith(
            f"Error: cannot create output directory {Path(output)}: "
        )


class TestUnreadableSource:
    @pytest.fixture
    def main_file(self, tmp_path, monkeypatch):
        path = tmp_path / "Main.geno"
        path.write_text(MAIN_SOURCE)
        read_text = Path.read_text

        def refuse(self, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "Permission denied", str(self))
            return read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", refuse)
        return path

    @pytest.mark.parametrize(
        "command", [["check"], ["check", "--fix"], ["compile"], ["build"]]
    )
    def test_commands_report_one_line(self, main_file, capsys, command):
        self._assert_reported(capsys, main_file, [*command, str(main_file)])

    def test_unsafe_run_reports_one_line(self, main_file, capsys):
        self._assert_reported(capsys, main_file, ["run", "--unsafe", str(main_file)])

    def _assert_reported(self, capsys, main_file, argv):
        assert _exit_status(argv) == 1
        assert capsys.readouterr().err == (
            f"Error: cannot read {main_file}: Permission denied\n"
        )

    def test_isolated_run_names_the_file(self, main_file):
        from geno.cli.run import _format_process_frontend_error
        from geno.project_resolution import resolve_project_context

        with pytest.raises(PermissionError) as error:
            resolve_project_context(main_file)
        assert _format_process_frontend_error(str(main_file), error.value) == (
            f"Error: cannot read {main_file}: Permission denied"
        )

    @pytest.mark.parametrize("function", ["check_path", "run_path"])
    def test_api_returns_a_diagnostic(self, main_file, function):
        import geno

        result = getattr(geno, function)(str(main_file))
        assert not result.ok
        assert "Permission denied" in result.diagnostics[0].message

    @pytest.mark.parametrize("backend", ["interpreter", "python"])
    def test_test_command_reports_the_file(self, main_file, capsys, backend):
        import json

        argv = ["test", "--json", "--backend", backend, str(main_file)]
        assert _exit_status(argv) == 1
        report = json.loads(capsys.readouterr().out)
        assert "Permission denied" in report["files"][0]["error"]

    def test_a_closed_stdout_is_not_a_source_error(self, tmp_path, monkeypatch):
        from geno.cli.compile import compile_file

        path = tmp_path / "Main.geno"
        path.write_text(MAIN_SOURCE)

        def closed(*args, **kwargs):
            raise BrokenPipeError(32, "Broken pipe")

        monkeypatch.setattr("builtins.print", closed)
        with pytest.raises(BrokenPipeError):
            compile_file(str(path))


@pytest.mark.parametrize("command", ["fmt", "migrate"])
def test_rewriting_a_directory_leaves_installed_packages(
    tmp_path, monkeypatch, capsys, command
):
    """`geno install` replaces a package whose content changed."""
    monkeypatch.chdir(tmp_path)
    source = 'func risky( ) -> Int with throw\n    throw "bad"\nend func\n'
    own = Path("sub", "Own.geno")
    installed = Path("geno_modules", "kit", "Kit.geno")
    for path in (own, installed):
        path.parent.mkdir(parents=True)
        path.write_text(source)

    assert _exit_status([command, "--check", "."]) == 1
    assert "geno_modules" not in capsys.readouterr().out
    assert not _exit_status([command, "."])
    assert not _exit_status([command, "--check", "."])
    assert own.read_text() != source
    assert installed.read_text() == source

    # A path that names the package is used as it is.
    assert not _exit_status([command, "geno_modules"])
    assert installed.read_text() == own.read_text()


class TestRewriteDiffs:
    """``fmt --diff`` and ``migrate --diff`` print patches that apply."""

    @pytest.mark.parametrize("command", ["fmt", "migrate"])
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    @pytest.mark.parametrize("ending", ["", "\n"])
    def test_patch_applies(
        self, tmp_path, monkeypatch, capsys, command, newline, ending
    ):
        monkeypatch.chdir(tmp_path)
        path = Path("a.geno")
        lines = [
            "// page\x0cbreak and line\u2028separator",
            "func risky( ) -> Int with throw",
            '    throw "bad"',
            "end func",
        ]
        path.write_bytes((newline.join(lines) + ending).encode())

        assert not _exit_status([command, "--diff", "a.geno"])
        patch = capsys.readouterr().out
        assert not _exit_status([command, "a.geno"])
        rewritten = path.read_bytes()
        assert rewritten.count(b"\r\n") == (
            rewritten.count(b"\n") if newline == "\r\n" else 0
        )

        path.write_bytes((newline.join(lines) + ending).encode())
        applied = subprocess.run(
            [
                *["git", "-c", "core.autocrlf=false"],
                *["apply", "-p0", "--whitespace=nowarn", "-"],
            ],
            input=patch.encode(),
            capture_output=True,
            timeout=30,
        )
        assert applied.returncode == 0, applied.stderr
        assert path.read_bytes() == rewritten


class TestStartupMistakes:
    """A bad port or path is reported in one line, before anything is served."""

    @pytest.mark.parametrize("command", ["dev", "serve", "lsp"])
    @pytest.mark.parametrize("port", ["99999", "-1", "http"])
    def test_port_out_of_range(self, capsys, command, port):
        assert _exit_status([command, "--port", port]) == 2
        assert "must be a port number from 0 to 65535" in capsys.readouterr().err

    @pytest.mark.parametrize("command", [["dev"], ["watch"], ["watch", "--test"]])
    def test_missing_target(self, tmp_path, capsys, command):
        assert _exit_status([*command, str(tmp_path / "nosuch")]) == 1
        assert "File not found" in capsys.readouterr().err


class TestGenoServe:
    """Test the hosted runtime CLI surface."""

    def test_serve_help(self):
        result = subprocess.run(
            [sys.executable, "-m", "geno", "serve", "--help"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == 0
        assert "/healthz" in result.stdout
        assert "--port" in result.stdout


class TestGenoDoc:
    """Test the 'geno doc' command."""

    def test_doc_single_file(self):
        """Generate docs from a single file."""
        with _closed_temp_geno() as f:
            f.write("""
/// Adds two integers.
func add(x: Int, y: Int) -> Int
    example 1, 2 -> 3
    return x + y
end func add

type Shape = Circle(radius: Float) | Rectangle(width: Float, height: Float)
""")
            f.flush()
            out = tempfile.NamedTemporaryFile(suffix=".html", delete=False)
            out.close()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "geno", "doc", f.name, "-o", out.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert result.returncode == 0
                assert "Documentation generated" in result.stdout

                with open(out.name) as html_f:
                    html = html_f.read()
                assert "<!DOCTYPE html>" in html
                assert "add" in html
                assert "Shape" in html
                assert "Circle" in html
                assert "Rectangle" in html
                assert "1, 2" in html  # example input
                assert "Adds two integers" in html  # doc comment
                assert "<nav>" in html  # navigation
            finally:
                os.unlink(f.name)
                os.unlink(out.name)

    def test_doc_multi_module(self):
        """Generate docs from a multi-module project."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Write two module files
            main_path = os.path.join(tmpdir, "Main.geno")
            with open(main_path, "w") as f:
                f.write("""
import Helper

func greet(name: String) -> String
    example "world" -> "hello world"
    return "hello " + name
end func greet
""")
            helper_path = os.path.join(tmpdir, "Helper.geno")
            with open(helper_path, "w") as f:
                f.write("""
func double(n: Int) -> Int
    example 5 -> 10
    return n * 2
end func double
""")
            out_path = os.path.join(tmpdir, "docs.html")
            result = subprocess.run(
                [sys.executable, "-m", "geno", "doc", tmpdir, "-o", out_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert result.returncode == 0
            assert "2 module(s)" in result.stdout

            with open(out_path) as f:
                html = f.read()
            assert "mod-Main" in html
            assert "mod-Helper" in html
            assert "greet" in html
            assert "double" in html

    def test_doc_reports_type_aliases_and_traits(self, tmp_path):
        """Generated docs include aliases and traits in output and counts."""
        source = tmp_path / "Main.geno"
        source.write_text(
            "/// Alias docs\n"
            "export type Label = String\n"
            "\n"
            "/// Trait docs\n"
            "trait Named\n"
            "    func name(self: Self) -> String\n"
            "end trait\n"
            "\n"
            "/// Function docs\n"
            "export func label(x: Label) -> Label\n"
            '    example "hi" -> "hi"\n'
            "    return x\n"
            "end func label\n",
            encoding="utf-8",
        )
        out_path = tmp_path / "docs.html"

        result = subprocess.run(
            [sys.executable, "-m", "geno", "doc", str(source), "-o", str(out_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert "1 module(s), 1 function(s), 1 type(s), 1 trait(s)" in result.stdout
        html = out_path.read_text(encoding="utf-8")
        assert "Alias docs" in html
        assert "Trait docs" in html
        assert 'href="#alias-Label"' in html
        assert 'href="#trait-Named"' in html

    def test_doc_direct_file_includes_sibling_imported_modules(self, tmp_path):
        """Direct-file docs include imported sibling modules without geno.toml."""
        main_path = tmp_path / "Main.geno"
        main_path.write_text(
            "import Helper\n"
            "func greet(name: String) -> String\n"
            '    example "world" -> "hello world"\n'
            "    return prefix() + name\n"
            "end func greet\n"
        )
        (tmp_path / "Helper.geno").write_text(
            "func prefix() -> String\n"
            '    example () -> "hello "\n'
            '    return "hello "\n'
            "end func prefix\n"
        )
        out_path = tmp_path / "docs.html"

        result = subprocess.run(
            [sys.executable, "-m", "geno", "doc", str(main_path), "-o", str(out_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert "2 module(s)" in result.stdout
        html = out_path.read_text()
        assert "mod-Main" in html
        assert "mod-Helper" in html
        assert "greet" in html
        assert "prefix" in html


class TestGenoDevServerBuild:
    """Test dev-server HTML build helpers without binding sockets."""

    def test_build_helper_resolves_direct_file_sibling_imports(self, tmp_path):
        from geno.__main__ import _build_dev_server_html

        main_path = tmp_path / "Main.geno"
        main_path.write_text(
            "import Utils\nfunc main() -> Int\n    return double(21)\nend func\n"
        )
        (tmp_path / "Utils.geno").write_text(
            "func double(x: Int) -> Int\n"
            "    example 2 -> 4\n"
            "    return x * 2\n"
            "end func\n"
        )

        html, build_error = _build_dev_server_html(main_path, title="Test App")

        assert build_error is None
        assert "<!DOCTYPE html>" in html
        assert "Module: Utils" in html
        assert "Test App" in html

    @pytest.mark.parametrize(
        ("name", "target"),
        [("Main", "."), ("Main", "Main.geno"), ("get_field", "get_field.geno")],
    )
    def test_build_helper_compiles_the_checked_module(self, tmp_path, name, target):
        """One module was parsed again: named constructor arguments failed.

        Its name is free: only a project has a namespace for each module."""
        from geno.__main__ import _build_dev_server_html

        (tmp_path / f"{name}.geno").write_text(
            "type State = State(x: Int, y: Int)\n"
            "func init() -> State\n    return State(y: 2, x: 1)\nend func\n"
            "func update(s: State, dt: Float) -> State\n    return s\nend func\n"
            "func render(s: State) -> Unit\nend func\n"
        )

        _html, build_error = _build_dev_server_html(tmp_path / target)

        assert build_error is None

    @pytest.mark.parametrize("target", [".", "Main.geno"])
    def test_build_helper_follows_the_projects_example_policy(self, tmp_path, target):
        from geno.__main__ import _build_dev_server_html

        (tmp_path / "geno.toml").write_text('[checks]\nexamples = "off"\n')
        (tmp_path / "Main.geno").write_text(
            "func double(x: Int) -> Int\n    return x * 2\nend func\n\n"
            "func main() -> Int\n    return double(21)\nend func\n"
        )

        _html, build_error = _build_dev_server_html(tmp_path / target)

        assert build_error is None

    def test_build_helper_typechecks_multi_module_browser_project(self, tmp_path):
        from geno.__main__ import _build_dev_server_html

        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\nfiles = ["App", "Bad"]\n',
            encoding="utf-8",
        )
        (tmp_path / "App.geno").write_text(
            "import Bad\n"
            '@untested("entry")\n'
            "func main() -> Int\n"
            "    return Bad.bad()\n"
            "end func\n",
            encoding="utf-8",
        )
        (tmp_path / "Bad.geno").write_text(
            '@untested("repro")\nfunc bad() -> Int\n    return "oops"\nend func\n',
            encoding="utf-8",
        )

        html, build_error = _build_dev_server_html(tmp_path)

        assert build_error is not None
        assert "Return type mismatch" in build_error
        assert "Build Error" in html

    @pytest.mark.parametrize(
        ("host", "origin"),
        [
            ("localhost:3210", None),
            ("127.0.0.1:3210", None),
            ("localhost:3210", "http://localhost:3210"),
            ("127.0.0.1:3210", "http://127.0.0.1:3210"),
        ],
    )
    def test_dev_header_policy_accepts_exact_loopback_authority(self, host, origin):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        headers = Message()
        headers.add_header("Host", host)
        if origin is not None:
            headers.add_header("Origin", origin)

        assert _dev_request_header_error(headers, 3210) is None

    @pytest.mark.parametrize(
        ("host", "origin"),
        [
            ("localhost", None),
            ("127.0.0.1", None),
            ("localhost", "http://localhost"),
            ("127.0.0.1", "http://127.0.0.1"),
        ],
    )
    def test_dev_header_policy_accepts_implicit_default_http_port(self, host, origin):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        headers = Message()
        headers.add_header("Host", host)
        if origin is not None:
            headers.add_header("Origin", origin)

        assert _dev_request_header_error(headers, 80) is None

    def test_dev_header_policy_rejects_explicit_empty_default_port(self):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        headers = Message()
        headers.add_header("Host", "localhost:")

        assert _dev_request_header_error(headers, 80) == 421

    @pytest.mark.parametrize(
        "host",
        [
            "attacker.test:3210",
            "localhost",
            "localhost:3211",
            "user@localhost:3210",
            "localhost:3210/path",
            "localhost:not-a-port",
            "[::1]:3210",
        ],
    )
    def test_dev_header_policy_rejects_dns_rebinding_hosts(self, host):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        headers = Message()
        headers.add_header("Host", host)

        assert _dev_request_header_error(headers, 3210) == 421

    def test_dev_header_policy_rejects_missing_and_duplicate_host(self):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        missing = Message()
        duplicate = Message()
        duplicate.add_header("Host", "localhost:3210")
        duplicate.add_header("Host", "localhost:3210")

        assert _dev_request_header_error(missing, 3210) == 421
        assert _dev_request_header_error(duplicate, 3210) == 421

    @pytest.mark.parametrize(
        "origin",
        [
            "null",
            "https://localhost:3210",
            "http://attacker.test:3210",
            "http://127.0.0.1:3210",
            "http://localhost:3211",
            "http://user@localhost:3210",
            "http://localhost:",
            "http://localhost:3210/path",
        ],
    )
    def test_dev_header_policy_rejects_cross_origin_requests(self, origin):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        headers = Message()
        headers.add_header("Host", "localhost:3210")
        headers.add_header("Origin", origin)

        assert _dev_request_header_error(headers, 3210) == 403

    def test_dev_header_policy_rejects_duplicate_origin(self):
        from email.message import Message

        from geno.cli.serve import _dev_request_header_error

        headers = Message()
        headers.add_header("Host", "localhost:3210")
        headers.add_header("Origin", "http://localhost:3210")
        headers.add_header("Origin", "http://localhost:3210")

        assert _dev_request_header_error(headers, 3210) == 403

    def test_dev_rejects_a_request_line_without_a_version(self, tmp_path):
        import socket
        import struct

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Unit\n    print(1)\nend func\n")
        server = subprocess.Popen(
            [sys.executable, "-u", "-m", "geno", "dev", str(app), "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert server.stdout is not None
            port = int(server.stdout.readline().rstrip().rpartition(":")[2])
            with socket.create_connection(("127.0.0.1", port)) as client:
                # A client that goes away, here with a reset, is not logged.
                client.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
            with socket.create_connection(("127.0.0.1", port), timeout=30) as client:
                client.sendall(b"GET /\r\n\r\n")
                response = client.recv(65536)
        finally:
            server.kill()
            _, stderr = server.communicate(timeout=30)
        assert response.startswith(b"HTTP/1.0 400 Bad Request\r\n"), response
        assert stderr == ""

    def test_dev_header_completion_and_expiry_have_single_winner(self):
        import socket
        import threading

        from geno.cli.serve import (
            _DEV_WRITE_TIMEOUT_SECONDS,
            _BoundedDevHTTPServer,
        )

        class FakeRequest:
            def __init__(self):
                self.closed = False
                self.shutdown_calls = []
                self.timeouts = []

            def shutdown(self, how):
                self.shutdown_calls.append(how)

            def close(self):
                self.closed = True

            def settimeout(self, timeout):
                self.timeouts.append(timeout)

        def server_with_deadline():
            server = object.__new__(_BoundedDevHTTPServer)
            server._header_timer_lock = threading.Lock()
            request = FakeRequest()
            timer = threading.Timer(60, lambda: None)
            server._header_timers = {request: timer}
            return server, request, timer

        server, request, timer = server_with_deadline()
        server.complete_request_headers(request)
        server._expire_headers(request)
        assert timer.finished.is_set() is True
        assert request.timeouts == [_DEV_WRITE_TIMEOUT_SECONDS]
        assert request.shutdown_calls == []
        assert request.closed is False

        server, request, timer = server_with_deadline()
        server._expire_headers(request)
        server.complete_request_headers(request)
        assert timer.finished.is_set() is False
        assert request.timeouts == []
        assert request.shutdown_calls == [socket.SHUT_RDWR]
        assert request.closed is True

    def test_dev_server_bounds_connections_and_releases_timed_out_slot(self):
        import http.client
        import http.server
        import socket
        import threading
        import time

        from geno.cli.serve import _BoundedDevHTTPServer

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                active_server = self.server
                assert isinstance(active_server, _BoundedDevHTTPServer)
                active_server.complete_request_headers(self.connection)
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                try:
                    self.wfile.write(b"ok")
                except OSError:
                    pass

            def log_message(self, _format, *_args):
                pass

        server = _BoundedDevHTTPServer(
            ("127.0.0.1", 0),
            Handler,
            max_connections=1,
            header_timeout=2.0,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = int(server.server_address[1])
        slow = socket.create_connection(("127.0.0.1", port), timeout=2)
        try:
            slow.sendall(b"GET / HTTP/1.1\r\n")
            deadline = time.monotonic() + 2
            while server._connection_slots._value != 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server._connection_slots._value == 0

            overflow = socket.create_connection(("127.0.0.1", port), timeout=2)
            try:
                assert b"503 Service Unavailable" in overflow.recv(4096)
            finally:
                overflow.close()

            deadline = time.monotonic() + 4
            while server._connection_slots._value != 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server._connection_slots._value == 1

            client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            client.request("GET", "/", headers={"Host": f"localhost:{port}"})
            response = client.getresponse()
            assert response.status == 200
            assert response.read() == b"ok"
            client.close()
        finally:
            slow.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_dev_sse_heartbeat_releases_client_slot(self):
        import http.server

        from geno.cli.serve import _BoundedDevHTTPServer, _serve_dev_sse

        server = _BoundedDevHTTPServer(
            ("127.0.0.1", 0), http.server.BaseHTTPRequestHandler, max_sse_clients=1
        )
        writes = []

        class Writer:
            def write(self, value):
                writes.append(value)
                server.stop_event.set()

            def flush(self):
                pass

        class Handler:
            wfile = Writer()

            def send_response(self, _status):
                pass

            def send_header(self, _name, _value):
                pass

            def end_headers(self):
                pass

            def send_error(self, _status, _message):
                raise AssertionError("SSE slot unexpectedly unavailable")

        try:
            _serve_dev_sse(Handler(), server)
            assert writes == [b": keepalive\n\n"]
            assert server._sse_slots._value == 1
        finally:
            server.server_close()

    def test_dev_sse_limit_preserves_capacity_for_normal_requests(self):
        import http.server
        import threading

        from geno.cli.serve import _BoundedDevHTTPServer, _serve_dev_sse

        server = _BoundedDevHTTPServer(
            ("127.0.0.1", 0), http.server.BaseHTTPRequestHandler, max_sse_clients=1
        )
        occupied = threading.Event()
        assert server.register_sse(occupied)
        errors = []

        class Handler:
            close_connection = False

            def send_error(self, status, message):
                errors.append((status, message))

        handler = Handler()
        try:
            _serve_dev_sse(handler, server)
            assert errors == [(503, "Too many live-reload clients")]
            assert handler.close_connection is True
            server.unregister_sse(occupied)
            assert server._sse_slots._value == 1
            assert server._connection_slots._value == 64
        finally:
            server.server_close()


class TestCliWatchResolution:
    """Test watched-file resolution for CLI watch surfaces."""

    def test_watch_run_defaults_to_process_sandbox(self, tmp_path, monkeypatch, capsys):
        import time

        from geno.cli import run as run_mod
        from geno.cli.watch import watch_run

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 1\nend func\n")
        calls = []

        def fake_run_file(*args, **kwargs):
            calls.append((args, kwargs))

        def stop_watch(_seconds):
            raise KeyboardInterrupt

        monkeypatch.setattr(run_mod, "run_file", fake_run_file)
        monkeypatch.setattr(time, "sleep", stop_watch)

        with pytest.raises(KeyboardInterrupt):
            watch_run(str(app))

        assert calls
        assert calls[0][1]["unsafe"] is False
        captured = capsys.readouterr()
        assert "Execution mode: process sandbox" in captured.out

    def test_watch_run_allows_explicit_unsafe_mode(self, tmp_path, monkeypatch, capsys):
        import time

        from geno.cli import run as run_mod
        from geno.cli.watch import watch_run

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 1\nend func\n")
        calls = []

        def fake_run_file(*args, **kwargs):
            calls.append((args, kwargs))

        def stop_watch(_seconds):
            raise KeyboardInterrupt

        monkeypatch.setattr(run_mod, "run_file", fake_run_file)
        monkeypatch.setattr(time, "sleep", stop_watch)

        with pytest.raises(KeyboardInterrupt):
            watch_run(str(app), unsafe=True)

        assert calls
        assert calls[0][1]["unsafe"] is True
        captured = capsys.readouterr()
        assert "Execution mode: unsafe interpreter" in captured.out

    def test_watch_cli_passes_explicit_unsafe_flag(self, tmp_path, monkeypatch):
        import geno.__main__ as cli_main
        from geno.__main__ import main

        app = tmp_path / "App.geno"
        app.write_text("func main() -> Int\n    return 1\nend func\n")
        calls = []

        def fake_watch_run(*args, **kwargs):
            calls.append((args, kwargs))

        monkeypatch.setattr(cli_main, "watch_run", fake_watch_run)
        monkeypatch.setattr(sys, "argv", ["geno", "watch", "--unsafe", str(app)])

        main()

        assert calls
        assert calls[0][1]["unsafe"] is True

    def test_watch_files_include_direct_file_and_sibling_imports(self, tmp_path):
        from geno.__main__ import _resolve_watch_files

        app = tmp_path / "App.gen"
        app.write_text(
            "import Utils\nfunc main() -> Int\n    return double(21)\nend func\n"
        )
        (tmp_path / "Utils.geno").write_text(
            "func double(x: Int) -> Int\n"
            "    example 2 -> 4\n"
            "    return x * 2\n"
            "end func\n"
        )
        (tmp_path / "Ignored.geno").write_text(
            "func noop() -> Int\n    example () -> 0\n    return 0\nend func\n"
        )

        watched = {path.name for path in _resolve_watch_files(app)}

        assert "App.gen" in watched
        assert "Utils.geno" in watched
        assert "Ignored.geno" not in watched

    def test_watch_files_survive_malformed_source(self, tmp_path):
        # A syntax/lex error in a watched file must not crash resolution: the whole
        # point of `geno watch` / `geno dev` is to keep running so the user can fix
        # the error and have it re-run on save. Previously ParseErrors/LexerError
        # escaped and killed the watch loop (and the dev live-reload thread).
        from geno.cli.watch import _resolve_watch_files, _snapshot_watch_mtimes

        for name, src in (
            ("Syntax.geno", "func main() -> Int\n  let x = @@@ broken\nend func\n"),
            ("Unterminated.geno", 'func main() -> Int\n  let x = "oops\nend func\n'),
        ):
            bad = tmp_path / name
            bad.write_text(src)
            # Neither call raises; resolution falls back to the target file.
            watched = {path.name for path in _resolve_watch_files(bad)}
            assert name in watched
            assert _snapshot_watch_mtimes(bad)
            bad.unlink()

    @pytest.mark.parametrize(
        ("name", "content"),
        [
            ("geno.toml", b"entrypoint = \n"),
            ("Main.geno", b"import Util\n"),
            ("Main.geno", b"\xff"),
            ("my-script.geno", b""),
        ],
        ids=["toml", "import cycle", "not utf-8", "module name"],
    )
    def test_watch_files_survive_an_invalid_project(self, tmp_path, name, content):
        from geno.cli.watch import _resolve_watch_files

        (tmp_path / "geno.toml").write_text('entrypoint = "Main"\n')
        (tmp_path / "Main.geno").write_text(MAIN_SOURCE)
        (tmp_path / "Util.geno").write_text("import Main\n")
        (tmp_path / name).write_bytes(content)

        watched = {path.name for path in _resolve_watch_files(tmp_path)}
        assert watched >= {"geno.toml", "Main.geno", "Util.geno", name}

    def test_watch_files_include_project_and_dependency_manifests(self, tmp_path):
        from geno.__main__ import _resolve_watch_files

        (tmp_path / "geno.toml").write_text(
            'entrypoint = "App"\n'
            'files = ["App.geno"]\n'
            "[dependencies.http-utils]\n"
            'git = "https://example.com/http-utils.git"\n'
        )
        (tmp_path / "App.geno").write_text(
            "import HttpUtils\nfunc main() -> Int\n    return status_code()\nend func\n"
        )
        dep_dir = tmp_path / "geno_modules" / "http-utils"
        dep_dir.mkdir(parents=True)
        (dep_dir / "HttpUtils.geno").write_text(
            "func status_code() -> Int\n"
            "    example () -> 204\n"
            "    return 204\n"
            "end func\n"
        )
        (dep_dir / "geno.toml").write_text('entrypoint = "HttpUtils"\n')

        watched = {
            path.relative_to(tmp_path).as_posix()
            for path in _resolve_watch_files(tmp_path)
        }

        assert "App.geno" in watched
        assert "geno.toml" in watched
        assert "geno_modules/http-utils/HttpUtils.geno" in watched
        assert "geno_modules/http-utils/geno.toml" in watched
