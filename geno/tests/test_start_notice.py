"""The warning before proposal 0032 changes which module a project starts."""

from __future__ import annotations

import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from geno.api import RunConfig, RunResult, check_path, run_path

HELPER = (
    "export func twice(n: Int) -> Int\n    example 2 -> 4\n    return n * 2\nend func\n"
)
MAIN = 'func main() -> Unit\n    print("{0}")\nend func\n'
APP = (
    "export type State = State(x: Int)\n"
    "export func init() -> State\n    return State(x: 0)\nend func\n"
    "export func update(s: State, dt: Float) -> State\n    return s\nend func\n"
    "export func render(s: State) -> Unit\nend func\n"
)
TESTS = 'import Lib\ntest "twice"\n    assert twice(2) == 4\nend test\n'


def _project(root: Path, files: dict[str, str], manifest: str = "") -> Path:
    (root / "geno.toml").write_text('name = "x"\n' + manifest, encoding="utf-8")
    for name, text in files.items():
        (root / f"{name}.geno").write_text(text.format(name), encoding="utf-8")
    return root


def _geno(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", *args], capture_output=True, text=True
    )


def _stop(picked: str, names: str, example: str, manifest: str = "geno.toml") -> str:
    return (
        f"No `entrypoint` is set, so Geno picked {picked}, but {names} can start; a "
        f"later release will stop and ask. Choose one in {manifest}, for example "
        f'`entrypoint = "{example}"`.'
    )


def _change(picked: str, later: str) -> str:
    return (
        f"No `entrypoint` is set, so Geno picked {picked}; a later release will pick "
        f"{later}, the only module that can start. Set `entrypoint` in geno.toml to "
        "choose."
    )


def _run(root: Path) -> RunResult:
    return run_path(str(root), RunConfig(capabilities={"print"}))


def _deprecations(root: Path) -> list[str]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _run(root)
    # The warning is the caller's, which Python shows by default.
    assert {item.filename for item in caught} <= {__file__}
    return [str(item.message) for item in caught]


ORDINARY_MAIN = (
    "export func main(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n"
)


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"App": MAIN, "Lib": HELPER}, id="one main"),
        pytest.param({"App": MAIN, "Main": MAIN}, id="Main among several"),
        pytest.param({"App": APP, "Lib": HELPER}, id="one app"),
        pytest.param({"Lib": HELPER, "Other": HELPER}, id="a library"),
        pytest.param({"Lib": HELPER, "ZTests": TESTS}, id="a tested library"),
        pytest.param({"Lib": HELPER, "Main": TESTS}, id="tests in Main"),
        pytest.param({"Lib": ORDINARY_MAIN, "Use": "import Lib\n" + HELPER}, id="an ordinary main"),
        pytest.param({"App": MAIN, "ZTests": "import App\n" + HELPER.removeprefix("export ") + TESTS.split("\n", 1)[1]}, id="a tested main"),
        pytest.param({"Main": MAIN, "Use": "import Main\n" + HELPER}, id="an imported Main"),
        pytest.param({"Model": "export func init() -> Int\n    return 1\nend func\n", "View": HELPER}, id="part of an app"),
    ],
)  # fmt: skip
def test_a_project_with_a_clear_choice_or_nothing_to_start_has_no_notice(
    tmp_path: Path, files: dict[str, str]
) -> None:
    assert _deprecations(_project(tmp_path, files)) == []


@pytest.mark.parametrize(
    ("files", "notice"),
    [
        pytest.param(
            {"App": MAIN, "Zed": MAIN}, _stop("Zed", "App and Zed", "Zed"), id="two mains"
        ),
        pytest.param(
            {"App": APP, "Tool": MAIN}, _stop("Tool", "App and Tool", "Tool"), id="an app and a main"
        ),
        pytest.param(
            {"App": MAIN, "Tool": MAIN, "Zlib": HELPER},
            _stop("Zlib", "App and Tool", "App"),
            id="picks one that cannot start",
        ),
        pytest.param(
            dict.fromkeys("ABCDE", MAIN),
            _stop("E", "A, B, C and 2 more", "E"),
            id="a folder of programs",
        ),
        pytest.param(
            {"App": MAIN, "Main": HELPER, "Zed": MAIN},
            _stop("Zed", "App and Zed", "Zed"),
            id="Main cannot start",
        ),
        pytest.param(
            {"Tool": HELPER + MAIN, "Use": "import Tool\n" + HELPER.replace("twice", "f")},
            _change("Use", "Tool"),
            id="an imported main",
        ),
        pytest.param(
            {"App": ORDINARY_MAIN, "Tool": MAIN, "Zlib": HELPER},
            _change("Zlib", "Tool"),
            id="a main that takes an argument",
        ),
    ],
)  # fmt: skip
def test_the_notice_says_what_will_change_and_its_advice_works(
    tmp_path: Path, files: dict[str, str], notice: str
) -> None:
    root = _project(tmp_path, files)
    assert _deprecations(root) == [notice]
    before = _run(root)
    for name, text in files.items():
        if text in (HELPER, ORDINARY_MAIN):
            continue
        _project(root, {}, f'entrypoint = "{name}"\n')
        assert _deprecations(root) == []
        result = _run(root)
        assert result.ok, result.diagnostics
        if f"picked {name}" in notice:
            assert result.output == before.output


def test_scripts_are_started_by_passing_the_file(tmp_path: Path) -> None:
    """`entrypoint` takes a PascalCase name, so it cannot name one of them."""
    root = _project(tmp_path, {"bye": MAIN, "hello": MAIN})
    notice = (
        "No `entrypoint` is set, so Geno picked hello, but bye and hello can start; "
        "a later release will stop and ask. Pass the file to start, or give it a "
        "PascalCase name and set `entrypoint` in geno.toml."
    )
    result = _geno("run", str(root))
    assert (result.stdout, result.stderr) == ("hello\n", f"Warning: {notice}\n")
    result = _geno("run", str(root / "bye.geno"))
    assert (result.stdout, result.stderr) == ("bye\n", "")

    (root / "App.geno").write_text(MAIN.format("App"), encoding="utf-8")
    result = _geno("run", str(root))
    assert result.stdout == "hello\n"
    assert _stop("hello", "App, bye and hello", "App") in result.stderr


def test_a_file_has_no_notice(tmp_path: Path) -> None:
    root = _project(tmp_path, {"App": MAIN, "Zed": MAIN})
    assert _deprecations(root / "App.geno") == []


def test_every_command_that_starts_a_module_warns(tmp_path: Path) -> None:
    root = _project(tmp_path, {"App": MAIN, "Zed": MAIN})
    warning = f"Warning: {_stop('Zed', 'App and Zed', 'Zed')}\n"
    out = str(tmp_path / "out")
    for command, output in (
        (["run"], "Zed\n"),
        (["run", "--unsafe"], "Zed\n"),
        (["compile"], None),
        (["compile", "--target", "js"], None),
        (["build", "--single-file", "-o", out], f"Built to {out}\n"),
    ):
        result = _geno(*command, str(root))
        assert (result.returncode, result.stderr) == (0, warning), command
        assert output is None or result.stdout == output, command

    result = _geno("run", "--json", "--cap", "print", str(root))
    assert (result.returncode, result.stderr) == (0, warning)
    payload = json.loads(result.stdout)
    assert (payload["output"], payload["diagnostics"]) == ("Zed\n", [])


def test_bundle_warns_when_it_falls_back_to_main(tmp_path: Path) -> None:
    root = _project(tmp_path, {"App": MAIN, "Main": HELPER, "Zed": MAIN})
    (root / "geno.toml").rename(root / "prod.toml")
    result = _geno("bundle", "--config", str(root / "prod.toml"))
    assert json.loads(result.stdout)["entrypoint"] == "Main"
    notice = _stop("Main", "App and Zed", "App", "prod.toml")
    assert result.stderr == f"Warning: {notice}\n"


@pytest.mark.skipif(sys.platform == "win32", reason="closes standard error in sh")
@pytest.mark.parametrize("command", [["run", "--json", "--cap", "print"], ["compile"]])
def test_the_notice_never_reaches_standard_output(
    tmp_path: Path, command: list[str]
) -> None:
    root = _project(tmp_path, {"App": MAIN, "Zed": MAIN})
    closed = subprocess.run(
        ["sh", "-c", 'exec "$@" 2>&-', "sh", sys.executable, "-m", "geno", *command, str(root)],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert closed.returncode == 0
    assert "No `entrypoint`" not in closed.stdout


def test_commands_that_start_nothing_do_not_warn(tmp_path: Path) -> None:
    root = _project(tmp_path, {"App": MAIN, "Zed": MAIN, "Lib": HELPER})
    for command in ("check", "test"):
        result = _geno(command, str(root))
        assert (result.returncode, result.stderr) == (0, ""), command
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert check_path(str(root)).diagnostics == []


def test_the_dev_server_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from geno.cli.serve import _build_dev_server_html

    root = _project(tmp_path, {"App": APP, "Zed": APP})
    _build_dev_server_html(root)
    assert capsys.readouterr().err == f"Warning: {_stop('Zed', 'App and Zed', 'Zed')}\n"
