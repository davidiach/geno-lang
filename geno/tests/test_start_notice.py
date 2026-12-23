"""The warning before proposal 0032 changes which module a project starts."""

from __future__ import annotations

import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from geno.api import RunConfig, check_path, run_path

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

STOP = "stop and ask for one"


def _project(root: Path, files: dict[str, str], manifest: str = "") -> Path:
    (root / "geno.toml").write_text('name = "x"\n' + manifest, encoding="utf-8")
    for name, text in files.items():
        (root / f"{name}.geno").write_text(text.format(name), encoding="utf-8")
    return root


def _geno(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", *args], capture_output=True, text=True
    )


def _notice(now: str, change: str) -> str:
    return (
        f"No `entrypoint` is set, so Geno picked {now}; a later release will {change}. "
        f'To keep {now}, add `entrypoint = "{now}"` to geno.toml or pass {now}.geno.'
    )


def _deprecations(root: Path) -> list[str]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        run_path(str(root), RunConfig(capabilities={"print"}))
    return [str(item.message) for item in caught]


@pytest.mark.parametrize(
    ("files", "notice"),
    [
        pytest.param({"App": MAIN, "Lib": HELPER}, None, id="one main"),
        pytest.param({"App": MAIN, "Main": MAIN}, None, id="Main among several"),
        pytest.param({"Main": HELPER, "Lib": HELPER}, None, id="a library with Main"),
        pytest.param({"Lib": HELPER, "LibTest": HELPER}, STOP, id="a library"),
        pytest.param({"Lib": HELPER}, None, id="one module"),
        pytest.param({"LibTest": 'test "t"\n    assert true\nend test\n'}, None, id="one test"),
        pytest.param({"App": MAIN, "Zed": MAIN}, ("Zed", STOP), id="several mains"),
        pytest.param({"Lib": HELPER, "ZTests": TESTS}, ("ZTests", "pick Lib"), id="tests"),
        pytest.param(
            {"Tool": HELPER + MAIN, "Use": "import Tool\n" + HELPER.replace("twice", "f")},
            ("Use", "pick Tool"),
            id="an imported main",
        ),
        pytest.param(
            {"Lib": "export func main(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n",
             "Use": "import Lib\n" + HELPER},
            None,
            id="a main that is an ordinary function",
        ),
        pytest.param({"App": APP, "Lib": HELPER}, None, id="one app"),
        pytest.param({"App": APP, "Tool": MAIN}, STOP, id="an app and a main"),
    ],
)  # fmt: skip
def test_the_notice_says_what_will_change(
    tmp_path: Path, files: dict[str, str], notice: tuple[str, str] | str | None
) -> None:
    root = _project(tmp_path, files)
    if notice is None:
        expected = []
    else:
        now, change = (sorted(files)[-1], notice) if notice == STOP else notice
        expected = [_notice(now, change)]
    assert _deprecations(root) == expected
    # Following the advice, either way, ends it.
    if expected:
        assert _deprecations(root / f"{now}.geno") == []
        _project(root, {}, f'entrypoint = "{now}"\n')
        assert _deprecations(root) == []


def test_every_command_that_starts_a_module_warns(tmp_path: Path) -> None:
    root = _project(tmp_path, {"App": MAIN, "Zed": MAIN})
    warning = f"Warning: {_notice('Zed', STOP)}\n"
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
    assert capsys.readouterr().err == f"Warning: {_notice('Zed', STOP)}\n"
