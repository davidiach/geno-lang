"""What the commands of ``geno`` accept, report and leave alone."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import NamedTuple

import pytest

import geno.__main__ as cli_main

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


class Outcome(NamedTuple):
    status: int
    out: str
    err: str


@pytest.fixture
def geno(capsys, monkeypatch, tmp_path):
    """Run ``geno`` in *tmp_path* in this process."""
    monkeypatch.chdir(tmp_path)

    def run(*args: str) -> Outcome:
        capsys.readouterr()
        try:
            status = cli_main.main(list(args)) or 0
        except SystemExit as exc:
            status = exc.code if isinstance(exc.code, int) else 1
        captured = capsys.readouterr()
        return Outcome(status, captured.out, captured.err)

    return run


MAIN = """\
func greet(name: String) -> String
    example "a" -> "Hello, a"
    return "Hello, " + name
end func

func main() -> String
    return greet("World")
end func
"""

FAILING_TEST = """\
import Main

test "greet"
    assert Main.greet("a") == "nope"
end test
"""

WRONG_EXAMPLE = """\
func deep() -> Int
    example () -> 2
    return 1
end func
"""


def _project(root: Path, manifest: str | None) -> None:
    (root / "src").mkdir()
    (root / "Main.geno").write_text(MAIN)
    (root / "MainTest.geno").write_text(FAILING_TEST)
    (root / "src" / "Deep.geno").write_text(WRONG_EXAMPLE)
    if manifest is not None:
        (root / "geno.toml").write_text(manifest)


class TestSkippedFiles:
    """`geno test DIR` and `geno check DIR` name the files they leave out."""

    LISTED = 'entrypoint = "Main"\nfiles = ["Main"]\n'

    @pytest.mark.parametrize(
        ("command", "action"), [("check", "checked"), ("test", "tested")]
    )
    def test_files_the_manifest_does_not_list(self, geno, tmp_path, command, action):
        _project(tmp_path, self.LISTED)
        result = geno(command, ".")
        assert result.status == 0
        assert result.err.splitlines() == [
            f"Warning: 2 .geno files were not {action}, because `files` in "
            "geno.toml does not list them. Add them to `files`:",
            "  MainTest.geno",
            f"  {Path('src', 'Deep.geno')}",
        ]

    @pytest.mark.parametrize(
        ("command", "action"), [("check", "checked"), ("test", "tested")]
    )
    def test_sub_folder_of_a_project_without_files(
        self, geno, tmp_path, command, action
    ):
        _project(tmp_path, 'entrypoint = "Main"\n')
        (tmp_path / "MainTest.geno").unlink()
        result = geno(command, str(tmp_path))
        assert result.status == 0
        first, *names = result.err.splitlines()
        assert first.startswith(
            f"Warning: 1 .geno file in a sub-folder was not {action}, because "
            "geno.toml has no `files` list"
        )
        assert names == [f"  {Path('src', 'Deep.geno')}"]

    def test_without_a_manifest_check_names_sub_folders_and_test_runs_them(
        self, geno, tmp_path
    ):
        _project(tmp_path, None)
        checked = geno("check", ".")
        assert checked.status == 0
        assert checked.err.splitlines() == [
            "Warning: 1 .geno file in a sub-folder was not checked:",
            f"  {Path('src', 'Deep.geno')}",
        ]
        tested = geno("test", ".")
        assert tested.status == 1
        assert "expected 2, got 1" in tested.out
        assert tested.err == ""

    @pytest.mark.parametrize(
        "backend", ["interpreter", "python", pytest.param("all", marks=needs_node)]
    )
    def test_json_lists_them_on_every_backend(self, geno, tmp_path, backend):
        _project(tmp_path, self.LISTED)
        result = geno("test", ".", "--json", "--backend", backend)
        assert (result.status, result.err) == (0, "")
        payload = json.loads(result.out)
        assert payload["success"] is True
        assert payload["skipped_files"] == [
            str((tmp_path / name).resolve()) for name in ("MainTest.geno",)
        ] + [str((tmp_path / "src" / "Deep.geno").resolve())]

    def test_they_are_named_when_the_project_has_an_error_too(self, geno, tmp_path):
        _project(tmp_path, self.LISTED)
        (tmp_path / "Main.geno").write_text("func main() -> Int\n  return 'x'\n")
        for command in ("check", "test"):
            result = geno(command, ".")
            assert result.status == 1
            assert "MainTest.geno" in result.err

    def test_nothing_is_said_when_every_file_belongs(self, geno, tmp_path):
        """Nor about packages, hidden folders and projects of their own."""
        _project(tmp_path, 'files = ["Main", "MainTest", "src/Deep"]\n')
        for folder in (".cache", "geno_modules/dep", "env/lib/site-packages", "other"):
            (tmp_path / folder).mkdir(parents=True)
            (tmp_path / folder / "X.geno").write_text(WRONG_EXAMPLE)
        (tmp_path / "other" / "geno.toml").write_text("")
        assert geno("check", ".").err == ""
        result = geno("test", ".", "--json")
        assert "skipped_files" not in json.loads(result.out)
        # A file is not the project.
        (tmp_path / "geno.toml").write_text(self.LISTED)
        assert geno("check", "Main.geno").err == ""
        assert geno("test", "Main.geno").err == ""

    @pytest.mark.parametrize("template", ["minimal", "cli", "web", "api", "lib"])
    def test_a_new_test_module_of_a_template_runs(self, geno, tmp_path, template):
        assert geno("init", "app", "--template", template).status == 0
        manifest = (tmp_path / "app" / "geno.toml").read_text()
        assert "files" not in manifest
        (tmp_path / "app" / "AppTest.geno").write_text(
            'test "fails"\n    assert false\nend test\n'
        )
        assert geno("check", "app").status == 0
        result = geno("test", "app")
        assert result.status == 1
        assert "AppTest.geno" in result.out


class TestFilterThatMatchesNothing:
    """`geno test --filter` with a typo must not pass."""

    BACKENDS = ["interpreter", "python", pytest.param("all", marks=needs_node)]

    @pytest.mark.parametrize("backend", BACKENDS)
    @pytest.mark.parametrize("manifest", [None, 'entrypoint = "Main"\n'])
    def test_it_is_an_error(self, geno, tmp_path, backend, manifest):
        (tmp_path / "Main.geno").write_text(MAIN)
        if manifest is not None:
            (tmp_path / "geno.toml").write_text(manifest)
        args = ("test", ".", "--backend", backend, "--filter")
        result = geno(*args, "gret")
        assert result.status == 1
        assert result.err == (
            "Error: No example or test block matches the filter 'gret'. It is "
            "compared with whole names; for a part of a name, write '*gret*'\n"
        )
        result = geno(*args, "x*", "--json")
        payload = json.loads(result.out)
        assert (result.status, payload["success"]) == (1, False)
        assert payload["error"] == "No example or test block matches the filter 'x*'"
        for pattern in ("greet", "gr*", ""):
            assert geno(*args, pattern).status == 0
        assert "error" not in json.loads(geno(*args, "greet", "--json").out)

    def test_a_test_block_or_property_is_a_match(self, geno, tmp_path):
        (tmp_path / "a.geno").write_text(
            "func half(n: Int) -> Int\n"
            "    return n / 2\n"
            "end func\n"
            'test "block"\n'
            "    assert half(4) == 2\n"
            "end test\n"
        )
        assert geno("test", "a.geno", "--filter", "block").status == 0
        # The function has no example, so only a property check selects it.
        assert geno("test", "a.geno", "--filter", "half").status == 1
        assert geno("test", "a.geno", "--filter", "half", "--properties").status == 0
        result = geno("test", "a.geno", "--filter", "hlf", "--properties")
        assert result.status == 1
        assert "No example, test block or property check matches" in result.err

    def test_a_file_that_does_not_load_is_the_error(self, geno, tmp_path):
        (tmp_path / "a.geno").write_text("func\n")
        result = geno("test", ".", "--filter", "nope")
        assert result.status == 1
        assert "matches the filter" not in result.err


class TestUnknownOptions:
    """An option Geno does not have is never dropped or taken for another one."""

    @pytest.fixture
    def ran(self, monkeypatch):
        """What ``geno run`` would run, as the arguments of ``run_file``."""
        calls: list[dict] = []
        monkeypatch.setattr(
            cli_main,
            "run_file",
            lambda *args, **kwargs: calls.append({"file": args[0], **kwargs}),
        )
        return calls

    @pytest.mark.parametrize(
        ("argv", "named"),
        [
            (["--no-such", "a.geno"], "--no-such"),
            (["--no-such", "5", "a.geno"], "--no-such"),
            (["--unsaf", "a.geno"], "--unsaf. Did you mean --unsafe?"),
            (["--time=5", "a.geno", "x"], "--time=5. Did you mean --timeout?"),
            # With a `--`, what is before it does not reach the program.
            (["a.geno", "--timout", "--", "x"], "--timout. Did you mean --timeout?"),
        ],
    )
    def test_run_refuses_one_that_only_geno_would_read(self, geno, ran, argv, named):
        result = geno("run", *argv)
        assert result.status == 2
        assert result.err.endswith(f"error: unrecognized arguments: {named}\n")
        assert ran == []

    def test_run_refuses_one_before_the_command(self, geno, ran):
        assert geno("--no-such", "run", "a.geno").status == 2
        assert ran == []

    @pytest.mark.parametrize(
        ("argument", "near"),
        [
            ("--timout", "--timeout"),
            ("--unsaf", "--unsafe"),
            ("--max_steps=5", "--max-steps"),
            ("-json", "--json"),
        ],
    )
    def test_run_warns_of_a_likely_typo_after_the_file(self, geno, ran, argument, near):
        result = geno("run", "--cap", "env", "a.geno", argument, "5")
        assert result.status == 0
        assert result.err == (
            f"Warning: {argument} goes to the program, because Geno has no such "
            f"option. Did you mean {near}? Write `--` before the program's own "
            "arguments to hide this warning.\n"
        )
        assert ran[0]["program_args"] == [argument, "5"]
        assert (ran[0]["unsafe"], ran[0]["json_output"]) == (False, False)

    @pytest.mark.parametrize(
        "argv",
        [
            ["a.geno", "--output", "f", "-v", "-5", "--x=--json"],
            ["a.geno", "--", "--timout", "5"],
            ["--", "a.geno", "--timout", "--", "5"],
        ],
    )
    def test_run_passes_the_programs_own_arguments_silently(self, geno, ran, argv):
        result = geno("run", *argv)
        assert (result.status, result.err) == (0, "")
        own = argv[2:] if "--" in argv else argv[1:]
        assert (ran[0]["file"], ran[0]["program_args"]) == ("a.geno", own)

    def test_a_file_named_like_an_option_value(self, geno, ran):
        result = geno("run", "--allow-env", "HOME", "--nope", "HOME")
        assert result.status == 2
        geno("run", "--allow-env", "HOME", "HOME", "--nope")
        assert ran[0]["program_args"] == ["--nope"]

    @pytest.mark.parametrize(
        ("argv", "near"),
        [
            (["test", ".", "--filt", "x"], "--filter"),
            (["check", "a.geno", "--tar", "browser"], "--target"),
            (["fmt", "--chek"], "--check"),
        ],
    )
    def test_other_commands_refuse_abbreviations(self, geno, argv, near):
        result = geno(*argv)
        assert result.status == 2
        assert result.err.endswith(f"Did you mean {near}?\n")

    @pytest.mark.parametrize("flag", ["--esm", "--source-map"])
    def test_python_output_refuses_javascript_options(self, geno, tmp_path, flag):
        (tmp_path / "a.geno").write_text(MAIN)
        result = geno("compile", "a.geno", flag, "-o", "a.py")
        assert result.status == 2
        assert result.err.endswith(f"argument {flag}: requires --target js\n")
        assert not (tmp_path / "a.py").exists()
