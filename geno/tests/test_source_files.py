"""Source files as the commands read and rewrite them: encoding, line
endings, and names and nesting the host cannot take."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import geno
from geno.mcp_server import GenoMcpServer, McpServerConfig
from geno.source_files import rewrite_source
from geno.tests.test_mcp_server import _call_tool

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _geno(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=_REPO_ROOT,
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
def test_rewriting_a_file_keeps_its_line_endings(
    tmp_path: Path, command: list[str], before: str, after: str, newline: str
) -> None:
    path = tmp_path / "Main.geno"
    path.write_bytes(before.replace("\n", newline).encode())
    _geno(*command, str(path))
    assert path.read_bytes() == after.replace("\n", newline).encode()


@pytest.mark.parametrize(
    ("tool", "after"), [("geno_fmt", _FORMATTED), ("geno_fix", _FIXED)]
)
def test_mcp_tools_keep_line_endings(tmp_path: Path, tool: str, after: str) -> None:
    path = tmp_path / "Main.geno"
    path.write_bytes(_MESSY.replace("\n", "\r\n").encode())
    server = GenoMcpServer(McpServerConfig(root=tmp_path))
    result = _call_tool(server, tool, {"path": "Main.geno", "write": True})
    assert result["structuredContent"]["ok"] is True
    assert path.read_bytes() == after.replace("\n", "\r\n").encode()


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
