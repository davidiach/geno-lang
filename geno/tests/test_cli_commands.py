"""What the commands of ``geno`` accept, report and leave alone."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

import geno.__main__ as cli_main
import geno.stdin_source as stdin_source

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


class Outcome(NamedTuple):
    status: int
    out: str
    err: str


@pytest.fixture
def geno(capsys, monkeypatch, tmp_path):
    """Run ``geno`` in *tmp_path* in this process."""
    monkeypatch.chdir(tmp_path)

    def run(*args: str, stdin: bytes | None = None) -> Outcome:
        capsys.readouterr()
        monkeypatch.setattr(stdin_source, "_text", None)
        if stdin is not None:
            text = io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8")
            monkeypatch.setattr("sys.stdin", text)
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


GOOD = """\
func main() -> Int
    return 0
end func
"""

MISSPELLED = """\
func main() -> Int
    return lenght([1])
end func
"""


class TestCheckPaths:
    """`geno check` takes several paths, none at all, and reports JSON."""

    def test_the_default_is_the_current_directory(self, geno, tmp_path):
        (tmp_path / "Main.geno").write_text(MISSPELLED)
        assert geno("check") == geno("check", ".")
        assert geno("check").status == 1

    def test_every_path_is_checked(self, geno, tmp_path):
        (tmp_path / "A.geno").write_text(MISSPELLED)
        (tmp_path / "B.geno").write_text(GOOD)
        result = geno("check", "A.geno", "B.geno", "Gone.geno")
        assert result.status == 1
        assert result.out.startswith("Type check passed: B.geno\n")
        assert "Undefined function: lenght" in result.err
        assert "Error: File not found: Gone.geno\n" in result.err
        assert result.err.endswith("2 of 3 paths have errors: A.geno, Gone.geno\n")

    def test_an_error_that_two_paths_reach_is_shown_once(self, geno, tmp_path):
        (tmp_path / "Lib.geno").write_text(
            'export func one() -> Int\n    example () -> 1\n    return "1"\nend func\n'
        )
        (tmp_path / "Main.geno").write_text(
            "import Lib\n\nfunc main() -> Int\n    return Lib.one()\nend func\n"
        )
        result = geno("check", "Lib.geno", "Main.geno")
        assert result.status == 1
        assert result.err.count("Type Error:") == 1
        assert result.err.endswith("2 of 2 paths have errors: Lib.geno, Main.geno\n")
        report = json.loads(geno("check", "--json", "Lib.geno", "Main.geno").out)
        assert len(report["diagnostics"]) == 1
        assert [path["errors"] for path in report["paths"]] == [1, 1]

    def test_json_holds_the_errors_of_every_module(self, geno, tmp_path):
        (tmp_path / "geno.toml").write_text('files = ["Main", "Lib", "Other"]\n')
        (tmp_path / "Main.geno").write_text(
            "import Lib\nimport Other\n\n"
            "func main() -> Int\n    return lenght([1])\nend func\n"
        )
        for name in ("Lib", "Other", "Extra"):
            (tmp_path / f"{name}.geno").write_text(
                f"func {name.lower()}() -> Int\n    example () -> 1\n"
                '    return "1"\nend func\n'
            )
        result = geno("check", "--json", ".", "Lib.geno")
        assert (result.status, result.err) == (1, "")
        report = json.loads(result.out)
        # Main imports broken modules, so its own error waits.
        assert [found["location"] for found in report["diagnostics"]] == [
            {"filename": str(tmp_path / name), "line": 3, "column": 5}
            for name in ("Lib.geno", "Other.geno")
        ]
        assert [path["errors"] for path in report["paths"]] == [2, 1]
        assert report["paths"][0]["skipped_files"] == [str(tmp_path / "Extra.geno")]
        result = geno("check", ".", "Lib.geno", "Other.geno")
        assert result.err.count("Type Error:") == 2
        assert "  Extra.geno\n" in result.err

        # A missing module does not hide the errors of the program that imports it.
        source = 'import Gone\n\nfunc main() -> Int\n    return "1"\nend func\n'
        report = json.loads(geno("check", "--json", "-", stdin=source.encode()).out)
        assert [found["location"] for found in report["diagnostics"]] == [
            {"filename": "<stdin>", "line": line, "column": column}
            for line, column in ((1, 1), (4, 5))
        ]

    def test_syntax_errors_that_two_paths_reach_are_shown_once(self, geno, tmp_path):
        broken = "export func {0}() -> Int\n    return )\nend func\n"
        for name in ("A", "B", "C"):
            (tmp_path / f"{name}.geno").write_text(broken.format(name.lower()))
        (tmp_path / "Main.geno").write_text(
            f"import A\nimport B\n\n{broken.format('own')}"
        )
        (tmp_path / "More.geno").write_text(
            f"import A\nimport C\n\n{broken.format('own')}"
        )
        result = geno("check", "Main.geno", "More.geno", "B.geno")
        assert "Parse Errors (3 errors):\n" in result.err
        assert "Parse Errors (2 errors):\n" in result.err
        for name in ("A", "B", "C", "Main", "More"):
            assert result.err.count(f"{tmp_path / name}.geno:") == 1, result.err
        report = json.loads(geno("check", "--json", "Main.geno", "More.geno").out)
        assert [path["errors"] for path in report["paths"]] == [3, 3]
        assert len(report["diagnostics"]) == 5

    def test_fix_repeats_over_every_path(self, geno, tmp_path):
        # The mistakes in Lib hide those in Main, which comes first.
        main, lib = tmp_path / "Main.geno", tmp_path / "Lib.geno"
        sources = [
            "import Lib\n\nfunc main() -> Int\n    return Lib.size([1]) {0} 1\nend func\n",
            "export func size(xs: List[Int]) -> Int\n    example [1] -> 1\n"
            "    if true{0} then\n        return {1}([1])\n    end if\n"
            "    return length(xs)\nend func\n",
        ]
        main.write_text(sources[0].format("&& true and 1 == 1 && 1 =="))
        lib.write_text(sources[1].format(" && true" * 15, "lenght"))
        result = geno("check", "--fix", "Main.geno", "Lib.geno")
        assert result.out.startswith(
            "Applied 2 fixes to Main.geno\nApplied 16 fixes to Lib.geno\n"
        )
        assert "&&" not in main.read_text()
        assert lib.read_text() == sources[1].format(" and true" * 15, "length")

        main.write_text(sources[0].format("+"))
        lib.write_text(sources[1].format("", "lenght"))
        result = geno("check", "--fix", "--json", "Main.geno", "Lib.geno")
        assert (result.status, result.err) == (0, "")
        report = json.loads(result.out)
        assert [path["applied"] for path in report["paths"]] == [0, 1]

    def test_json_holds_what_run_json_holds(self, geno, tmp_path):
        (tmp_path / "A.geno").write_text(MISSPELLED)
        result = geno("check", "--json", "A.geno")
        assert (result.status, result.err) == (1, "")
        report = json.loads(result.out)
        assert report["ok"] is False
        assert report["paths"] == [
            {"path": "A.geno", "ok": False, "errors": 1, "warnings": 0}
        ]
        [found] = report["diagnostics"]
        assert (found["code"], found["severity"]) == ("E302", "error")
        assert found["location"]["line"], found["location"]["column"] == (2, 12)
        assert found["location"]["filename"] == str(tmp_path / "A.geno")
        assert found["fixes"][0]["edits"][0]["text"] == "length"
        assert (
            report["diagnostics"]
            == (json.loads(geno("run", "--json", "A.geno").out)["diagnostics"])
        )

    def test_json_holds_warnings_and_every_parse_error(self, geno, tmp_path):
        (tmp_path / "Warns.geno").write_text(
            'func main() -> String\n    let name = "a"\n    return "Hi {name}"\n'
            "end func\n"
        )
        (tmp_path / "Broken.geno").write_text(
            "func a() -> Int\n    return )\nend func\n\n"
            "func b() -> Int\n    return )\nend func\n"
        )
        report = json.loads(geno("check", "--json", "Warns.geno").out)
        assert report["ok"] is True
        assert [d["severity"] for d in report["diagnostics"]] == ["warning"]
        report = json.loads(geno("check", "--json", "Broken.geno").out)
        assert [d["location"]["line"] for d in report["diagnostics"]] == [2, 6]

    @pytest.mark.parametrize(
        ("manifest", "message"),
        [
            ("[package\n", "Expected"),
            ('targets = ["moon"]\n', "moon"),
        ],
    )
    def test_json_holds_a_manifest_error(self, geno, tmp_path, manifest, message):
        (tmp_path / "geno.toml").write_text(manifest)
        (tmp_path / "Main.geno").write_text(GOOD)
        result = geno("check", "--json")
        assert (result.status, result.err) == (1, "")
        [found] = json.loads(result.out)["diagnostics"]
        assert found["code"] == "E204"
        assert message in found["message"]

    def test_json_names_the_target_when_there_are_several(self, geno, tmp_path):
        (tmp_path / "geno.toml").write_text('targets = ["python-cli", "browser"]\n')
        (tmp_path / "Main.geno").write_text(
            'func main() -> Unit with fs\n    fs_write_text("a", "b")\nend func\n'
        )
        report = json.loads(geno("check", "--json").out)
        assert report["diagnostics"][0]["message"].startswith("[browser] ")
        report = json.loads(geno("check", "--json", "--target", "browser").out)
        assert not report["diagnostics"][0]["message"].startswith("[")

    def test_json_lists_skipped_files(self, geno, tmp_path):
        _project(tmp_path, 'files = ["Main", "MainTest"]\n')
        result = geno("check", "--json")
        assert (result.status, result.err) == (0, "")
        [path] = json.loads(result.out)["paths"]
        assert path["skipped_files"] == [str(tmp_path / "src" / "Deep.geno")]

    def test_fix_edits_every_path_first(self, geno, tmp_path):
        for name in ("A.geno", "B.geno"):
            (tmp_path / name).write_text(MISSPELLED)
        result = geno("check", "--fix", "A.geno", "B.geno")
        assert result.status == 0
        assert "Applied 1 fix to A.geno\nApplied 1 fix to B.geno\n" in result.out
        (tmp_path / "A.geno").write_text(MISSPELLED)
        report = json.loads(geno("check", "--fix", "--json", "A.geno").out)
        assert (report["ok"], report["paths"][0]["applied"]) == (True, 1)


class TestFormatPaths:
    def test_every_path_is_formatted_once(self, geno, tmp_path):
        (tmp_path / "sub").mkdir()
        for name in ("A.geno", "sub/B.geno", "C.geno"):
            (tmp_path / name).write_text("func main()->Int\n  return 0\nend func\n")
        result = geno("fmt", "A.geno", "sub", "sub/B.geno")
        assert (result.status, result.err) == (0, "")
        assert result.out.count("Formatted: ") == 2
        assert (tmp_path / "sub/B.geno").read_text() == GOOD
        assert geno("fmt", "--check", "A.geno", "C.geno").status == 1

    def test_a_missing_path_does_not_hide_the_others(self, geno, tmp_path):
        (tmp_path / "A.geno").write_text("func main()->Int\n  return 0\nend func\n")
        result = geno("fmt", "Gone.geno", "A.geno")
        assert (result.status, result.err) == (1, "Error: 'Gone.geno' not found\n")
        assert (tmp_path / "A.geno").read_text() == GOOD


class TestStandardInput:
    """`-` is a program on standard input, in the current directory."""

    def test_check(self, geno, tmp_path):
        result = geno("check", "-", stdin=GOOD.encode())
        assert (result.status, result.err) == (0, "")
        assert result.out.startswith("Type check passed: <stdin>\n")
        result = geno("check", "-", stdin=MISSPELLED.replace("\n", "\r\n").encode())
        assert result.status == 1
        assert result.err == (
            "Type Error: <stdin>:2:12: Undefined function: lenght. "
            "Did you mean 'length'?\n"
            "      return lenght([1])\n"
            "             ^\n"
            "  fix: Change 'lenght' to 'length'\n"
        )
        report = json.loads(geno("check", "--json", "-", stdin=b"func main(").out)
        assert report["paths"][0]["path"] == "<stdin>"
        assert report["diagnostics"][0]["location"]["filename"] == "<stdin>"

    @pytest.mark.parametrize("command", ["check", "run"])
    def test_imports_and_targets_come_from_the_current_project(
        self, geno, tmp_path, command
    ):
        (tmp_path / "geno.toml").write_text('targets = ["browser"]\n')
        (tmp_path / "Lib.geno").write_text(
            "export func one() -> Int\n    example () -> 1\n    return 1\nend func\n"
        )
        program = "import Lib\n\nfunc main() -> Unit\n    print(Lib.one())\nend func\n"
        assert geno(command, "-", stdin=program.encode()).status == 0
        program = 'func main() -> Unit with fs\n    fs_write_text("a", "b")\nend func\n'
        result = geno(command, "-", stdin=program.encode())
        assert result.status == 1
        assert "'fs_write_text' is not available on the 'browser' target" in result.err

    @pytest.mark.parametrize("lane", [(), ("--unsafe",)])
    def test_run(self, geno, lane):
        program = 'func main() -> Int\n    print("hi")\n    return 1 / 0\nend func\n'
        failed = subprocess.run(
            [sys.executable, "-m", "geno", "run", *lane, "-"],
            input=program,
            capture_output=True,
            text=True,
        )
        assert (failed.returncode, failed.stdout) == (1, "hi\n")
        assert "  <stdin>:3:12 in main\n      return 1 / 0\n" in failed.stderr
        result = geno("run", *lane, "-", "--", "x", stdin=MAIN.encode())
        assert (result.status, result.out) == (0, "=> Hello, World\n")

    def test_run_json(self, geno):
        result = geno("run", "--json", "-", stdin=MAIN.encode())
        assert json.loads(result.out)["value"] == "Hello, World"
        result = geno("run", "--json", "-", stdin=MISSPELLED.encode())
        [found] = json.loads(result.out)["diagnostics"]
        assert found["location"]["filename"] == "<stdin>"

    def test_the_grant_hint_repeats_the_dash(self, geno):
        program = 'func main() -> Unit\n    fs_write_text("a", "b")\nend func\n'
        result = geno("run", "-", stdin=program.encode())
        assert "geno run --cap clock,fs,print,random -\n" in result.err

    @pytest.mark.parametrize("command", ["check", "fmt", "run", "run --json"])
    def test_bytes_that_are_not_utf8(self, geno, command):
        result = geno(*command.split(), "-", stdin=b'func main() "\xff"')
        assert result.status == 1
        assert "cannot read <stdin>: 'utf-8' codec" in result.out + result.err

    def test_fmt_writes_to_standard_output(self, geno):
        ugly = b"func main()->Int\r\n  return 0\r\nend func\r\n"
        result = geno("fmt", "-", stdin=ugly)
        assert (result.status, result.err) == (0, "")
        assert result.out == GOOD.replace("\n", "\r\n")
        assert geno("fmt", "-", stdin=GOOD.encode()).out == GOOD
        assert geno("fmt", "--check", "-", stdin=GOOD.encode()).status == 0
        assert geno("fmt", "--check", "-", stdin=ugly) == Outcome(
            1, "Would reformat: <stdin>\n", ""
        )
        patch = geno("fmt", "--diff", "-", stdin=ugly).out
        assert patch.startswith("--- <stdin>\n+++ <stdin>\n")

    def test_what_cannot_be_combined_is_a_usage_error(self, geno, tmp_path):
        (tmp_path / "A.geno").write_text(GOOD)
        assert geno("check", "--fix", "-", stdin=b"").status == 2
        assert geno("fmt", "-", "A.geno", stdin=b"").status == 2


ENTRIES = """@untested("prints")
func seed() -> Int
    print("seeding")
    return 258
end func

@untested("async")
async func later() -> String
    return await soon()
end func

@untested("async")
async func soon() -> String
    return "later"
end func

func refuse() -> Result[Int, String]
    example () -> Err("no")
    return Err("no")
end func

func add(a: Int, b: Int = 1) -> Int
    example (1, 2) -> 3
    return a + b
end func

@untested("generic")
func none[T]() -> List[T]
    return []
end func

@untested("fails")
func crash() -> Unit
    panic("boom")
end func

@untested("reads the environment")
func class() -> Int
    return length(cli_args())
end func

func main() -> Unit
    print("main ran")
end func
"""
ENTRY_NAMES = (
    "--entry runs a function of the entry module that takes no parameters: "
    "seed, later, soon, refuse, crash, class, main"
)


class TestRunEntry:
    """`geno run --entry NAME` runs that function as it runs `main`."""

    @pytest.fixture
    def app(self, tmp_path):
        (tmp_path / "app.geno").write_text(ENTRIES)
        return "app.geno"

    @pytest.mark.parametrize("lane", [(), ("--unsafe",)])
    @pytest.mark.parametrize(
        ("entry", "status", "out", "err"),
        [
            ("seed", 2, "seeding\n", ""),
            ("later", 0, "=> later\n", ""),
            ("refuse", 1, "", "Error: no\n"),
            ("main", 0, "main ran\n", ""),
        ],
    )
    def test_the_result_is_handled_as_that_of_main(
        self, geno, app, lane, entry, status, out, err
    ):
        result = geno("run", *lane, "--entry", entry, app)
        assert (result.status or 0, result.out, result.err) == (status, out, err)

    def test_json(self, geno, app, tmp_path):
        result = geno("run", "--json", "--cap", "print", "--entry", "seed", app)
        report = json.loads(result.out)
        assert (result.status, report["ok"]) == (2, True)
        assert (report["value"], report["output"]) == (258, "seeding\n")
        result = geno("run", "--json", "--entry", "refuse", app)
        assert (result.status, json.loads(result.out)["ok"]) == (1, True)
        result = geno("run", "--json", "--entry", "sed", app)
        report = json.loads(result.out)
        assert (result.status, report["ok"]) == (1, False)
        assert [found["message"] for found in report["diagnostics"]] == [
            f"{tmp_path / app} has no function 'sed'. {ENTRY_NAMES}"
        ]

    @pytest.mark.parametrize("lane", [(), ("--unsafe",)])
    @pytest.mark.parametrize(
        ("entry", "problem"),
        [
            ("sed", "{path} has no function 'sed'"),
            ("", "{path} has no function ''"),
            ("add", "'add' takes parameters"),
            ("none", "'none' has type parameters"),
        ],
    )
    def test_a_name_that_cannot_run_lists_the_others(
        self, geno, app, tmp_path, lane, entry, problem
    ):
        result = geno("run", *lane, "--entry", entry, app)
        assert (result.status, result.out) == (1, "")
        problem = problem.format(path=tmp_path / app)
        assert result.err == f"Error: {problem}. {ENTRY_NAMES}\n"

    def test_a_module_without_such_a_function(self, geno, tmp_path):
        (tmp_path / "app.geno").write_text("type T = T()\n")
        result = geno("run", "--entry", "main", "app.geno")
        assert result.status == 1
        assert result.err.endswith("that takes no parameters: there is none\n")

    def test_arguments_and_the_grant_hint(self, geno, app):
        result = geno("run", app, "--entry", "class", "--", "a", "b")
        assert result.status == 1
        assert (
            "  geno run --cap clock,env,print,random --entry class app.geno -- a b\n"
            in result.err
        )
        result = geno("run", app, "--entry=class", "--cap", "env", "--", "a", "b")
        assert (result.status, result.out, result.err) == (2, "", "")

    @pytest.mark.parametrize("lane", [(), ("--unsafe",)])
    def test_a_failure_names_the_function(self, lane):
        # No `main`, so only the option makes this a program that runs.
        source = ENTRIES[: ENTRIES.index("func main")]
        failed = subprocess.run(
            [sys.executable, "-m", "geno", "run", *lane, "--entry", "crash", "-"],
            input=source,
            capture_output=True,
            text=True,
        )
        assert failed.returncode == 1
        assert failed.stderr == (
            "Stack trace (most recent call last):\n"
            "  <stdin>:34:5 in crash\n"
            '      panic("boom")\n'
            "      ^\n"
            "Runtime Error: boom\n"
        )

    @pytest.mark.parametrize("lane", [(), ("--unsafe",)])
    def test_a_project_runs_its_entry_modules_own_function(self, geno, tmp_path, lane):
        (tmp_path / "geno.toml").write_text('entrypoint = "App"\n')
        (tmp_path / "Base.geno").write_text(
            'export func seed() -> String\n    example () -> "base"\n'
            '    return "base"\nend func\n'
            'export func only() -> String\n    example () -> "only"\n'
            '    return "only"\nend func\n'
        )
        (tmp_path / "App.geno").write_text(
            "export import Base\n\n"
            'func seed() -> String\n    example () -> "own"\n'
            '    return "own"\nend func\n\n'
            'func main() -> Unit\n    print("main ran")\nend func\n'
        )
        result = geno("run", *lane, ".", "--entry", "seed")
        assert (result.out, result.err) == ("=> own\n", "")
        result = geno("run", *lane, ".", "--entry", "only")
        assert result.status == 1
        assert "App.geno has no function 'only'. --entry runs" in result.err

    def test_other_commands_do_not_have_it(self, geno, app):
        for command in ("compile", "build"):
            result = geno(command, "--entry", "seed", app)
            assert result.status == 2
            assert "--entry" in result.err
