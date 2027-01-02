"""What the commands of ``geno`` accept, report and leave alone."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import NamedTuple

import pytest

from geno.__main__ import main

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
            status = main(list(args)) or 0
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
