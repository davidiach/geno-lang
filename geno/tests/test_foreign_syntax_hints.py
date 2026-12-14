"""Other languages' spellings get a diagnostic that names Geno's form.

Each case is a habit a model or a person carries over from another language.
Where the rewrite is certain the diagnostic carries a fix, and applying the
fixes (``geno.fix``, as ``geno check --fix`` does) yields a program that
checks.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import geno
from geno.diagnostics import apply_fix

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _program(body: str) -> str:
    return (
        "func main() -> Unit\n"
        "    let x = 2\n"
        "    let xs = [1, 2]\n"
        f"    {body}\n"
        "end func\n"
    )


def _first(source: str):
    result = geno.check(source)
    assert not result.ok
    return result.diagnostics[0]


@pytest.mark.parametrize(
    ("body", "message", "title"),
    [
        ("print(x);", "remove the ';'", "Remove ';'"),
        ("let y = x;\n    print(y)", "remove the ';'", "Remove ';'"),
        ("const y = 1\n    print(y)", "Geno has no 'const'", "Change 'const'"),
        ('if x < 0 then\n        raise "bad"\n    end if', "no 'raise'", "Call panic"),
        ("print('one')", "double quotes", "Use double quotes"),
        ("print('say \"hi\"')", "double quotes", "Use double quotes"),
        ("print(`x is ${x}`)", "f-string", "Write an f-string"),
        ("let y: int = 1\n    print(y)", "write 'Int', not 'int'", "Change 'int'"),
        ('let y: str = ""\n    print(y)', "write 'String'", "Change 'str'"),
        ("let y: List<Int> = xs\n    print(y)", "List[Int]", "Write type arguments"),
        (
            "for i in 0..x do\n        print(i)\n    end for",
            "no range operator",
            "Write 'range(0, x)'",
        ),
        (
            "for i in 1..=x do\n        print(i)\n    end for",
            "no range operator",
            "Write 'range(1, x + 1)'",
        ),
        (
            "for i in 0..<length(xs) do\n        print(i)\n    end for",
            "no range operator",
            "Write 'range(0, length(xs))'",
        ),
        ("for i in 0...x do\n        print(i)\n    end for", "no range operator", None),
        ("print(xs.map(v -> v * 2))", "fn(x) -> body", "Write fn(...)"),
        (
            "print(xs.fold(initial: 0, reducer: (a, b) -> a + b))",
            "fn(x) -> body",
            "Write fn(...)",
        ),
        ("print(xs.map(fn v -> v * 2))", "in parentheses", "Add parentheses"),
        ("print(xs.map(|v| v * 2))", "not |x| body", "Write 'fn(v) ->'"),
        ("print(x > 0 ? 1 : 2)", "no '? :' operator", None),
        ("var y: Int\n    y = 1", "'var y' needs a value", None),
        (
            "match x with\n        case 1 -> print(1)\n        case _ -> print(2)\n"
            "    end match",
            "with '|', not 'case'",
            "Change 'case' to '|'",
        ),
        (
            "var i = 0\n    while i < 2 do\n        i = i + 1\n    end for",
            "closes with 'end while', not 'end for'",
            "Change 'for' to 'while'",
        ),
        (
            "assert x > 0",
            "'assert' is only allowed in a test block",
            None,
        ),
    ],
)
def test_a_statement_habit_gets_a_hint(body: str, message: str, title) -> None:
    source = _program(body)
    diagnostic = _first(source)
    assert message in diagnostic.message
    if title is None:
        assert diagnostic.fixes == ()
        return
    assert diagnostic.fixes[0].title.startswith(title)
    fixed = geno.fix(source)
    assert fixed.check.ok, [d.message for d in fixed.check.diagnostics]
    # The first fix alone resolves the diagnostic it belongs to.
    after = geno.check(apply_fix(source, diagnostic.fixes[0]))
    assert all(
        not (message in d.message and d.location == diagnostic.location)
        for d in after.diagnostics
    )


_MAIN = "\nfunc main() -> Int\n    return 1\nend func\n"


@pytest.mark.parametrize(
    ("declaration", "message", "title"),
    [
        (
            "def twice(n: Int) -> Int\n    example 1 -> 2\n    return n * 2\nend func",
            "with 'func', not 'def'",
            "Change 'def' to 'func'",
        ),
        (
            "function twice(n: Int) -> Int\n    example 1 -> 2\n"
            "    return n * 2\nend func",
            "not 'function'",
            "Change 'function'",
        ),
        (
            "fn twice(n: Int) -> Int\n    example 1 -> 2\n    return n * 2\nend func",
            "not 'fn'",
            "Change 'fn' to 'func'",
        ),
        (
            "fun twice(n: Int) -> Int\n    example 1 -> 2\n    return n * 2\nend func",
            "not 'fun'",
            "Change 'fun' to 'func'",
        ),
        ("struct Point { x: Int, y: Int }", "type with one constructor", "Write 'type"),
        ("enum Color { Red, Green, }", "type Color = First | Second", "Write 'type"),
        ("enum Color {\n    Red,\n    Green\n}", "enumeration", "Write 'type"),
        ("enum Shape { Dot(Int) }", "enumeration", None),
        ("class Point { }", "Geno has no classes", None),
        ("interface Shape { }", "as a trait", None),
        ("const limit = 3", "module constant with 'let'", "Change 'const'"),
        ("import math", "write 'import Math'", "Change 'math' to 'Math'"),
        (
            "func twice(n: Int): Int\n    example 1 -> 2\n    return n * 2\nend func",
            "after '->'",
            "Change ':' to '->'",
        ),
        (
            "func twice(n Int) -> Int\n    example 1 -> 2\n    return n * 2\nend func",
            "Write a ':' between parameter 'n'",
            "Insert ':'",
        ),
        (
            "func twice(n: Int) -> Int {\n    return n * 2\n}",
            "no braces",
            None,
        ),
        (
            "func twice(n: Int) -> Int\n    example 1 -> 2\n    return n * 2\nend func;",
            "remove the ';'",
            "Remove ';'",
        ),
    ],
)
def test_a_declaration_habit_gets_a_hint(declaration: str, message: str, title) -> None:
    source = declaration + "\n" + _MAIN
    diagnostic = _first(source)
    assert message in diagnostic.message
    if title is None:
        assert diagnostic.fixes == ()
        return
    assert diagnostic.fixes[0].title.startswith(title)
    fixed = geno.fix(source)
    assert fixed.check.ok, [d.message for d in fixed.check.diagnostics]


def test_struct_and_enum_fixes_write_geno_types() -> None:
    fixed = geno.fix(
        "struct Point { x: Int, y: Int }\n"
        "enum Color { Red, Green }\n"
        "func main() -> Int\n"
        "    return Point(1, 2).x\n"
        "end func\n"
    )
    assert fixed.check.ok
    assert fixed.source.startswith(
        "type Point = Point(x: Int, y: Int)\ntype Color = Red | Green\n"
    )


def test_nested_angle_brackets_and_lowercase_names_are_all_rewritten() -> None:
    fixed = geno.fix(
        "func f(ys: List<List<str>>) -> bool\n"
        "    example [] -> true\n"
        "    return length(ys) == 0\n"
        "end func\n" + _MAIN
    )
    assert fixed.check.ok
    assert fixed.source.startswith("func f(ys: List[List[String]]) -> Bool\n")


def test_a_valid_propagation_is_not_read_as_a_ternary() -> None:
    result = geno.check(
        "func f(x: Option[Int]) -> Option[Int]\n"
        "    example Some(1) -> Some(2)\n"
        "    let y = x?\n"
        "    let z = x? + 1\n"
        "    return Some(y + z - 1)\n"
        "end func\n"
    )
    assert result.ok, [d.message for d in result.diagnostics]


def test_names_that_are_only_spellings_elsewhere_stay_usable() -> None:
    """``case``, ``const`` and ``raise`` remain ordinary variable names."""
    result = geno.check(
        "func f(case: Int, raise: Int) -> Int\n"
        "    example 1, 2 -> 3\n"
        "    let const = case + raise\n"
        "    return const\n"
        "end func\n"
    )
    assert result.ok, [d.message for d in result.diagnostics]


def test_a_missing_initializer_is_reported_on_its_own_line() -> None:
    diagnostic = _first(_program("let y: Int\n    print(1)"))
    assert diagnostic.location is not None
    assert diagnostic.location.line == 4


def test_geno_check_fix_applies_lexer_fixes(tmp_path: Path) -> None:
    """The CLI applies a lexer error's fix (``&&``), not only the API."""
    path = tmp_path / "lexer.geno"
    path.write_text(
        "func ok(x: Int) -> Bool\n"
        "    example 1 -> true\n"
        "    return x > 0 && x < 5\n"
        "end func\n"
        "func name() -> String\n"
        '    example () -> "geno"\n'
        "    return 'geno'\n"
        "end func\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "geno", "check", "--fix", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=_REPO_ROOT,
    )

    assert result.returncode == 0, result.stderr
    assert "Applied 2 fixes" in result.stdout
    text = path.read_text(encoding="utf-8")
    assert "x > 0 and x < 5" in text
    assert 'return "geno"' in text
