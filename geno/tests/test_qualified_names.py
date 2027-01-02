"""Types and constructors written with the module or type they come from."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import geno

_SHAPES = """export type Shape = Circle(r: Int) | Empty

export func area(shape: Shape) -> Int
    example Circle(2) -> 12
    return match shape with | Circle(r) -> r * r * 3 | Empty -> 0 end match
end func
"""


def _geno_check(*arguments: str | Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "geno", "check", *map(str, arguments)],
        capture_output=True,
        text=True,
    )


def _errors(source: str) -> list:
    return geno.check(source).diagnostics


@pytest.mark.parametrize(
    ("imports", "prefix", "fixed_imports", "message"),
    [
        (
            "import Shapes",
            "Shapes",
            "import Shapes",
            "without its module: Circle, not Shapes.Circle",
        ),
        (
            "import Shapes as S",
            "S",
            "import Shapes as S\nimport Shapes (Circle, Shape)",
            "import Shapes (Circle), then write Circle",
        ),
        (
            "import Shapes (area)\nimport Shapes as S",
            "S",
            "import Shapes (area, Circle, Shape)\nimport Shapes as S",
            "import Shapes (Circle), then write Circle",
        ),
    ],
)
def test_a_module_s_constructor_and_type_lose_the_prefix(
    tmp_path, imports: str, prefix: str, fixed_imports: str, message: str
) -> None:
    (tmp_path / "Shapes.geno").write_text(_SHAPES)
    body = (
        "func main() -> Unit\n    let circle = {0}Circle(2)\n"
        "    let shape: {0}Shape = circle\n"
        "    match shape with\n        | {0}Circle(r) -> print(r)\n"
        "        | _ -> print({1}area(shape))\n    end match\nend func\n"
    )
    member = f"{prefix}." if "import Shapes (" not in imports else ""
    source = f"{imports}\n\n{body.format(prefix + '.', member)}"
    main = tmp_path / "main.geno"
    main.write_text(source)
    assert message in _geno_check(main).stderr
    assert _geno_check("--fix", main).returncode == 0
    assert main.read_text() == f"{fixed_imports}\n\n{body.format('', member)}"


def test_a_constructor_loses_its_type() -> None:
    source = (
        "type Color = Red | Mixed(depth: Int)\n\n"
        "func main() -> Int\n    let first = Color.Mixed(3)\n"
        "    let second = Option.Some(Color.Red)\n"
        "    return match first with | Color.Mixed(d) -> d | Color.Red -> 0 end match\n"
        "end func\n"
    )
    message = "A constructor is written without its type: Mixed, not Color.Mixed"
    assert _errors(source)[0].message == message
    fixed = geno.fix(source)
    assert fixed.source == source.replace("Color.", "").replace("Option.", "")
    assert geno.run(fixed.source).value == 3


def test_no_fix_where_the_name_may_be_another_one() -> None:
    """`Circle` alone would be this file's own."""
    main = "func main() -> Unit\n    print(Shapes.Circle(1))\nend func\n"
    own = f"import Shapes\ntype Mine = Circle(r: Int)\n\n{main}"
    other = f"import Shapes\nimport Rings (Circle)\n\n{main}"
    missing = main
    for source in (own, other, missing):
        errors = _errors(source)
        assert "without its" in errors[0].message
        assert geno.fix(source).source == source


def test_a_standard_module_s_constants_and_types() -> None:
    source = (
        "import Math\nimport Log\n\nfunc main() -> Unit\n"
        '    let record = Log.LogRecord(Log.Info, f"{Math.PI} {Math.E}")\n'
        "    print(Log.format_text(record))\nend func\n"
    )
    fixed = geno.fix(source)
    assert 'LogRecord(Info, f"{Math.pi()} {Math.e()}")' in fixed.source
    assert fixed.check.ok


def test_a_capitalized_field() -> None:
    (error,) = _errors(
        "type Point = Point(x: Int)\n\n"
        "func main() -> Unit\n    print(Point(1).X)\nend func\n"
    )
    assert "a field or a method, whose name starts with a small letter" in error.message


def test_a_module_under_another_name_keeps_its_types(tmp_path) -> None:
    (tmp_path / "Shapes.geno").write_text(_SHAPES)
    main = tmp_path / "main.geno"
    main.write_text(
        "import Shapes as S\n\nfunc main() -> Unit\n"
        "    print(S.area(Circle(2)))\nend func\n"
    )
    (error,) = geno.check_path(main).diagnostics
    assert error.message == (
        "Unknown constructor: Circle. It is in Shapes, which this file imports as "
        "S: add import Shapes (Circle)"
    )
    assert _geno_check("--fix", main).returncode == 0
    assert "import Shapes as S\nimport Shapes (Circle)\n" in main.read_text()
