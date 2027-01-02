"""Source files as the commands read and rewrite them: encoding, line
endings, and names and nesting the host cannot take."""

from __future__ import annotations

import codecs
import re
import subprocess
import sys
from pathlib import Path

import pytest

import geno
from geno.formatter import format_source
from geno.mcp_server import GenoMcpServer, McpServerConfig
from geno.repl import REPL
from geno.source_files import rewrite_source
from geno.tests.test_mcp_server import _call_tool

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _geno(*args: str, cwd: Path = _REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=cwd,
    )


@pytest.mark.parametrize(
    "command",
    [["check"], ["check", "--fix"], ["run"], ["run", "--unsafe"], ["test"], ["fmt"]],
    ids=" ".join,
)
def test_a_file_that_is_not_utf8_is_named(tmp_path: Path, command: list[str]) -> None:
    (tmp_path / "geno.toml").write_text('[project]\nname = "p"\nentrypoint = "Main"\n')
    (tmp_path / "Main.geno").write_text(
        "import Latin\n\nfunc main() -> Unit\n    print(1)\nend func\n"
    )
    latin = tmp_path / "Latin.geno"
    latin.write_bytes(
        b'func e() -> String\n    example () -> "\xe9"\n    return "\xe9"\nend func\n'
    )

    result = _geno(*command, str(tmp_path))
    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert f"cannot read {latin}: 'utf-8' codec can't decode byte 0xe9" in output
    assert "Manifest" not in output


_MESSY = "func main() -> Unit\n    let xs = [1 ,2]\n    print(xs.lenght())\nend func\n"
_FORMATTED = _MESSY.replace("1 ,2", "1, 2")
_FIXED = _MESSY.replace("lenght", "length")


@pytest.mark.parametrize("mark", [b"", codecs.BOM_UTF8], ids=["", "marked"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("command", "before", "after"),
    [
        (["fmt"], _MESSY, _FORMATTED),
        (["check", "--fix"], _MESSY, _FIXED),
        (
            ["migrate"],
            _FIXED.replace("xs.length()", "square(3)"),
            _FIXED.replace("xs.length()", "(3 * 3)"),
        ),
    ],
)
def test_rewriting_a_file_keeps_its_line_endings_and_byte_order_mark(
    tmp_path: Path,
    command: list[str],
    before: str,
    after: str,
    newline: str,
    mark: bytes,
) -> None:
    path = tmp_path / "Main.geno"
    path.write_bytes(mark + before.replace("\n", newline).encode())
    _geno(*command, str(path))
    assert path.read_bytes() == mark + after.replace("\n", newline).encode()


@pytest.mark.parametrize("mark", [b"", codecs.BOM_UTF8], ids=["", "marked"])
@pytest.mark.parametrize(
    ("tool", "after"), [("geno_fmt", _FORMATTED), ("geno_fix", _FIXED)]
)
def test_mcp_tools_keep_line_endings_and_byte_order_mark(
    tmp_path: Path, tool: str, after: str, mark: bytes
) -> None:
    path = tmp_path / "Main.geno"
    path.write_bytes(mark + _MESSY.replace("\n", "\r\n").encode())
    server = GenoMcpServer(McpServerConfig(root=tmp_path))
    result = _call_tool(server, tool, {"path": "Main.geno", "write": True})
    assert result["structuredContent"]["ok"] is True
    assert path.read_bytes() == mark + after.replace("\n", "\r\n").encode()


_LINE = 'func main() -> Int with io print("a") return lenght([1]) end func\n'
_MARK = "\ufeff"


@pytest.mark.parametrize(
    "command",
    [["check"], ["run"], ["run", "--unsafe"], ["test"], ["compile"], ["check", "."]],
    ids=" ".join,
)
def test_a_byte_order_mark_is_no_part_of_the_program(
    tmp_path: Path, command: list[str]
) -> None:
    """The report is the one for the same project without the marks."""
    reports = []
    for mark in ("", _MARK):
        (tmp_path / "geno.toml").write_text(f'{mark}entrypoint = "Main"\n', "utf-8")
        (tmp_path / "Lib.geno").write_text(
            f"{mark}export func one() -> Int example () -> 1 return 1 end func\n",
            "utf-8",
        )
        (tmp_path / "Main.geno").write_text(
            f"{mark}import Lib func main() -> Int return lenght([Lib.one()]) end func\n",
            "utf-8",
        )
        paths = ["Main.geno"] if "." not in command else []
        result = _geno(*command, *paths, cwd=tmp_path)
        text = re.sub(r"\d+ms|[\d.]+s\b", "", result.stdout + result.stderr)
        reports.append((result.returncode, text))
    assert reports[0] == reports[1]
    assert reports[0][0] == 1
    assert "Main.geno:1:38" in reports[0][1]


@pytest.mark.parametrize("lane", [[], ["--unsafe"]])
def test_a_runtime_report_shows_the_marked_line(tmp_path: Path, lane: list) -> None:
    path = tmp_path / "Main.geno"
    path.write_text(_MARK + "func main() -> Int return 1 / 0 end func\n", "utf-8")
    result = _geno("run", *lane, str(path))
    assert (
        f"  {path}:1:27 in main\n"
        "      func main() -> Int return 1 / 0 end func\n"
        "                                ^\n"
    ) in result.stderr


def test_a_byte_order_mark_in_source_text() -> None:
    marked, plain = _MARK + _LINE, _LINE
    assert geno.check(marked).diagnostics == geno.check(plain).diagnostics
    fixed = geno.fix(marked)
    assert fixed.source == _MARK + geno.fix(plain).source
    assert fixed.check.ok
    config = geno.RunConfig(capabilities={"print"}, modules={"Lib": marked})
    assert geno.run(fixed.source, config=geno.RunConfig(capabilities={"print"})).ok
    found = geno.run("import Lib\nfunc main() -> Unit\nend func\n", config=config)
    assert "Undefined function: lenght" in found.diagnostics[0].message
    assert format_source(_MARK + _MESSY) == _MARK + _FORMATTED
    assert geno.constrain_prefix(_MARK + "func main(").valid
    lints = 'func main() -> String let a: String = "b" return "{a}" end func\n'
    assert geno.check(_MARK + lints).diagnostics == geno.check(lints).diagnostics
    # Only at the start.
    middle = geno.check(plain + _MARK).diagnostics[0]
    assert middle.message == "Unexpected character: '\\ufeff'"


def test_the_repl_loads_a_marked_file(tmp_path: Path, capsys) -> None:
    path = tmp_path / "Lib.geno"
    path.write_text(
        _MARK + "func one() -> Int example () -> 1 return 1 end func", "utf-8"
    )
    REPL()._load_file(str(path))
    assert "Loaded 1 definitions." in capsys.readouterr().out


def test_fmt_diff_of_a_marked_file_applies(tmp_path: Path) -> None:
    path = tmp_path / "Main.geno"
    path.write_text(_MARK + "func main()->Int\n    return 1\nend func\n", "utf-8")
    patch = _geno("fmt", "--diff", str(path)).stdout
    assert f"\n-{_MARK}func main()->Int\n+{_MARK}func main() -> Int\n" in patch


def test_mixed_line_endings_become_the_most_common_one(tmp_path: Path) -> None:
    path = tmp_path / "Main.geno"
    path.write_bytes(b"a\r\nb\r\nc\n")
    rewrite_source(path, "x\ny\n")
    assert path.read_bytes() == b"x\r\ny\r\n"
    path.write_bytes(b"a\r\nb\nc\n")
    rewrite_source(path, "x\ny\n")
    assert path.read_bytes() == b"x\ny\n"


def test_an_import_no_file_can_be_named_after_is_a_missing_module(
    tmp_path: Path,
) -> None:
    name = "A" + "b" * 300
    source = f"import {name}\nfunc main() -> Unit\n    print(1)\nend func\n"
    path = tmp_path / "Main.geno"
    path.write_text(source)
    for command in (["check"], ["check", "--fix"], ["run"]):
        result = _geno(*command, str(path))
        assert result.returncode == 1
        assert f"Error: Module '{name}' not found" in result.stderr
    assert geno.fix(source, "Main.geno").source == source
    assert geno.check(source).ok == geno.check(source.replace(name, "Abb")).ok


def test_check_fix_reports_nesting_too_deep_as_check_does(tmp_path: Path) -> None:
    path = tmp_path / "Main.geno"
    chain = " + ".join(["1"] * 2000)
    path.write_text(f"func main() -> Unit\n    print({chain})\nend func\n")
    result = _geno("check", "--fix", str(path))
    assert result.returncode == 1
    assert "Error: expression nesting is too deep" in result.stderr
    assert "Traceback" not in result.stderr
