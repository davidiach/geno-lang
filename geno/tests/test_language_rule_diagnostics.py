"""The surface rules of Geno are rejected by `geno check`, with the remedy.

Each case writes Geno the way another language would and asserts the
diagnostic names the Geno spelling. These used to be a prose list for
contributors writing `.geno` code; the checker is the reference, and this pins
that it stays one.
"""

from __future__ import annotations

import pytest

import geno


def _function(body: str, *, signature: str = "f(n: Int) -> Int") -> str:
    lines = "".join(f"    {line}\n" for line in body.strip("\n").split("\n"))
    return f"func {signature}\n    example 1 -> 1\n{lines}end func\n"


RULES = {
    "mutable bindings use var": (
        _function("let mut x: Int = n\nx = x + 1\nreturn x"),
        "Geno has no 'let mut'; declare a mutable variable with 'var'",
    ),
    "booleans are lowercase": (
        _function("return True", signature="f(n: Int) -> Bool"),
        "Booleans are lowercase in Geno: write 'true'",
    ),
    "strings concatenate with +": (
        _function('return s ++ "b"', signature="f(s: String) -> String"),
        "Geno concatenates with '+'; '++' is not an operator",
    ),
    "three or more parameters take named arguments": (
        "func add3(a: Int, b: Int, c: Int) -> Int\n"
        "    example (1, 2, 3) -> 6\n"
        "    return a + b + c\n"
        "end func\n" + _function("return add3(n, 2, 3)"),
        "use named arguments for clarity: add3(a: ..., b: ..., c: ...)",
    ),
    "functions carry an example": (
        "func f(n: Int) -> Int\n    return n\nend func\n",
        "Function 'f' must have at least one example clause",
    ),
    "parameters are annotated": (
        "func f(n) -> Int\n    example 1 -> 1\n    return n\nend func\n",
        "Expected ':'",
    ),
    "reserved words are not parameter names": (
        _function("return end", signature="f(end: Int) -> Int"),
        "'end' is a reserved word and cannot be a name",
    ),
    "blocks close with their own terminator": (
        _function("if n > 0 then\n    return n\nend\nreturn 0"),
        "this block closes with 'end if'",
    ),
    "if takes then": (
        _function("if n > 0\n    return n\nend if\nreturn 0"),
        "Expected 'then'",
    ),
    "for takes do": (
        _function("var t = 0\nfor i in range(0, n)\n    t = t + i\nend for\nreturn t"),
        "Expected 'do'",
    ),
    "throw was removed": (
        _function('throw "x"'),
        "'throw' was removed in Geno 0.6. Return Err(...)",
    ),
    "functions are snake_case": (
        "func AddOne(n: Int) -> Int\n    example 1 -> 2\n    return n + 1\nend func\n",
        "Expected function name",
    ),
    "types are PascalCase": (
        "type point = { x: Int }\n" + _function("return n"),
        "Expected type name",
    ),
}


@pytest.mark.parametrize("rule", sorted(RULES))
def test_check_rejects_the_foreign_spelling(rule: str) -> None:
    source, expected = RULES[rule]
    result = geno.check(source)

    assert not result.ok
    messages = [str(diagnostic) for diagnostic in result.diagnostics]
    assert any(expected in message for message in messages), messages


def test_integer_division_truncates() -> None:
    result = geno.run(
        "func main() -> List[Int]\n    return [7 / 2, -7 / 2]\nend func\n"
    )

    assert result.ok, result.diagnostics
    assert result.value == [3, -3]
