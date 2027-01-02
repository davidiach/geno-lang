"""Whole forms of other languages name Geno's form, and say it with a fix.

Each fix here is exact: the fixed program checks and does what the written one
does in its own language.
"""

from __future__ import annotations

import pytest

import geno
from geno.diagnostics import apply_fix

_DECLARATIONS = """type Point = Point(x: Int, y: Int)

func pair(a: Int, b: Int) -> Int
    example 1, 2 -> 12
    return a * 10 + b
end func
"""


def _program(body: str, result: str = "Int") -> str:
    lines = "\n".join(f"    {line}" if line else "" for line in body.split("\n"))
    return f"{_DECLARATIONS}\nfunc main() -> {result}\n{lines}\nend func\n"


def _first(source: str):
    result = geno.check(source)
    assert not result.ok
    return result.diagnostics[0]


@pytest.mark.parametrize(
    ("body", "message", "rewritten", "value"),
    [
        (
            "match Some(3) with\n    | Some(v) if v > 2 -> return v\n"
            "    | _ -> return 0\nend match",
            "with 'when', not 'if'",
            "| Some(v) when v > 2 -> return v",
            3,
        ),
        (
            "return match Some(3) with | Some(v) if v > 2 -> v | _ -> 0 end match",
            "with 'when', not 'if'",
            "| Some(v) when v > 2 -> v",
            3,
        ),
        ("return pair(a=1, b = 2 + 1)", "as in f(a: 1)", "pair(a: 1, b: 2 + 1)", 13),
        ("return Point(x=4, y=5).x", "as in Point(x: 1)", "Point(x: 4, y: 5).x", 4),
        (
            "let p = Point(1, 2)\nlet q = p with (x = 3)\nreturn q.x",
            "as in value with (x: 1)",
            "p with (x: 3)",
            3,
        ),
        (
            "let p = Point(1, 2)\nlet q = p with { x: 3, y: p.x }\nreturn q.y",
            "as in value with (x: ...)",
            "p with (x: 3, y: p.x)",
            1,
        ),
        (
            "let p = Point(1, 2)\nlet q = p with x = 3\nreturn q.x",
            "as in value with (x: ...)",
            "p with (x: 3)",
            3,
        ),
        (
            "var a = 1\nvar b = 2\na, b = b, a\nreturn pair(a, b)",
            "one variable at a time",
            "let (new_a, new_b) = (b, a)\n    a = new_a\n    b = new_b",
            21,
        ),
        (
            "var a = 1\nvar b = 2\n(a, b) = (b, a)\nreturn pair(a, b)",
            "one variable at a time",
            "let (new_a, new_b) = (b, a)\n    a = new_a\n    b = new_b",
            21,
        ),
        (
            "a, b = 0, 1\nfor i in range(5) do\n    a, b = b, a + b\nend for\nreturn a",
            "one variable at a time",
            "var (a, b) = (0, 1)",
            5,
        ),
        (
            "var xs = array_from_list([1, 2])\nxs[0], xs[1] = xs[1], xs[0]\n"
            "return xs[0]",
            "one variable at a time",
            "let (new_value, new_value2) = (xs[1], xs[0])\n    xs[0] = new_value\n",
            2,
        ),
        (
            'let m = {"a": 1}\nreturn m.get("b") ?? 7',
            "value.unwrap_or(default)",
            'm.get("b").unwrap_or(7)',
            7,
        ),
        (
            "let xs = [1, 2]\nreturn [0, ...xs, 3, ...xs].length()",
            "join lists with '+'",
            "([0] + xs + [3] + xs).length()",
            6,
        ),
        (
            "let xs = [1, 2]\nlet ys = [*xs]\nreturn ys.length()",
            "join lists with '+'",
            "let ys = [] + xs",
            2,
        ),
        (
            'let m = {"a": 1}\nlet n = {...m, "a": 2, "b": 3}\nreturn n["a"]',
            "a.merge(b)",
            'm.merge({"a": 2, "b": 3})',
            2,
        ),
        (
            "var left = [1, 2]\nvar sum = 0\nwhile let Some(x) = left.first() do\n"
            "    sum += x\n    // next\n    left = left.drop(1)\nend while\nreturn sum",
            "no 'while let'",
            "while true do\n      if let Some(x) = left.first() then\n"
            "          sum += x\n        // next\n          left = left.drop(1)\n"
            "      else\n        break\n      end if\n    end while",
            3,
        ),
        (
            "let m = {k: k * 2 for k in [1, 2, 3] if k > 1}\nreturn m[3]",
            "no map comprehension",
            "map_from_list([(k, k * 2) for k in [1, 2, 3] if k > 1])",
            6,
        ),
        (
            'let m = {k: v for k, v in [(1, "a")]}\nreturn m.size()',
            "writes the names in parentheses",
            'map_from_list([(k, v) for (k, v) in [(1, "a")]])',
            1,
        ),
        (
            "let s = {k % 2 for k in [1, 2, 3]}\nreturn s.size()",
            "no set comprehension",
            "set_from_list([k % 2 for k in [1, 2, 3]])",
            2,
        ),
        (
            "let p = Some(1)\nif p is None then\n    return 1\nend if\n"
            "if not p is not None then\n    return 2\nend if\nreturn 3",
            "value.is_none(), not 'value is None'",
            "if not p.is_some() then",
            3,
        ),
        (
            "let c = true\nif c is true then\n    return 1\nend if\nreturn 0",
            "compares with '==', not 'is'",
            "if c == true then",
            1,
        ),
        (
            "func twice(x: Int) -> Int\n    return x * 2\nend func twice\n"
            "return twice(4)",
            "cannot be declared inside another: move 'twice' out of it, or write "
            "let twice = fn(x: Int) do ... end fn",
            "let twice = fn(x: Int) do\n        return x * 2\n    end fn\n",
            8,
        ),
        (
            "let n = 3\nlet xs = [0] * (n + 1)\nreturn xs.length()",
            "To fill a list, write [value for i in range(n)]",
            "[0 for i in range(n + 1)]",
            4,
        ),
        (
            "let i = 2\nlet xs = i * [i]\nreturn xs.length()",
            "To fill a list",
            "[i for i2 in range(i)]",
            2,
        ),
        (
            "let c = false\nreturn 1 if c else 2 if not c else 3",
            "if condition then a else b end if",
            "return if c then 1 else if not c then 2 else 3 end if",
            2,
        ),
        (
            "return [x if x > 1 else 0 for x in [1, 2, 3] if x < 3].sum()",
            "if condition then a else b end if",
            "[if x > 1 then x else 0 end if for x in [1, 2, 3] if x < 3]",
            2,
        ),
        (
            "let f: (Int) -> Int = x => x + 1\nreturn f(1)",
            "fn(x) -> body, not (x) => body",
            "= fn(x) -> x + 1",
            2,
        ),
        (
            "return [1, 2].fold(initial: 0, reducer: (a, b) => a + b)",
            "fn(x) -> body, not (x) => body",
            "reducer: fn(a, b) -> a + b",
            3,
        ),
        (
            "let f = (x: Int) => x + 1\nlet g = () => 4\nreturn f(g())",
            "fn(x) -> body, not (x) => body",
            "let f = fn(x: Int) -> x + 1\n    let g = fn() -> 4",
            5,
        ),
        (
            "let f = (x: Int, y: Int) -> x + y\nreturn f(1, 2)",
            "fn(x) -> body",
            "let f = fn(x: Int, y: Int) -> x + y",
            3,
        ),
        (
            "let f: (Int) -> Int = (x) -> x + 1\nreturn f(1)",
            "fn(x) -> body",
            "= fn(x) -> x + 1",
            2,
        ),
        (
            "let f = fn(x: Int) ->\n    let y = x + 1\n    return y\nend fn\nreturn f(1)",
            "write fn(...) do ... end fn",
            "let f = fn(x: Int) do\n",
            2,
        ),
        (
            "let f = fn(x: Int) -> return x + 1\nreturn f(1)",
            "leave out 'return'",
            "fn(x: Int) -> x + 1",
            2,
        ),
        (
            "let m: Map<String, List<Int>> = {}\nreturn m.size()",
            "as in Map[String, List[Int]], not Map<String, List<Int>>",
            "let m: Map[String, List[Int]] = {}",
            0,
        ),
    ],
)
def test_a_foreign_form_is_named_and_rewritten(
    body: str, message: str, rewritten: str, value: int
) -> None:
    source = _program(body)
    diagnostic = _first(source)
    assert message in diagnostic.message
    assert diagnostic.fixes
    fixed = geno.fix(source)
    assert rewritten in fixed.source
    assert fixed.check.ok, [d.message for d in fixed.check.diagnostics]
    assert geno.run(fixed.source).value == value


@pytest.mark.parametrize(
    ("body", "message"),
    [
        # A default that calls something would be evaluated always.
        ('let m = {"a": 1}\nreturn m.get("b") ?? pair(1, 2)', "no '??'"),
        # `1 + (m.get("b") ?? 7)` or `(1 + m.get("b")) ?? 7`.
        ('let m = {"a": 1}\nreturn 1 + m.get("b") ?? 7', "no '??'"),
        ("return pair(...[1, 2])", "before an argument"),
        ('let m = {"a": 1}\nlet n = {"b": 1, ...m}\nreturn 1', "a.merge(b)"),
        (
            "let p = Some(1)\nlet q = p\nreturn 1 if p is q else 0",
            "with '==', not 'is'",
        ),
        # Python drops a negative count; `repeat` stops the program.
        ('let n = 2\nlet s = "-" * n\nreturn s.length()', "write s.repeat(n)"),
        ("let xs = [1, 2] * 2\nreturn xs.length()", "To fill a list"),
        ("let xs = [pair(1, 2)] * 2\nreturn xs.length()", "To fill a list"),
        (
            "func fact(n: Int) -> Int\n    return n * fact(n - 1)\nend func\n"
            "return fact(3)",
            "inside another: move 'fact' out of it",
        ),
        (
            "let f = (x: Int) => { return x + 1 }\nreturn f(1)",
            "one with statements is fn(x) do ... end fn",
        ),
        ('printf("%d", 1)\nreturn 1', "as in print(f"),
        ('return sprintf("%d", 1).length()', 'as in f"{n} items"'),
        ("type Inner = Inner(x: Int)\nreturn 1", "which goes outside every function"),
    ],
)
def test_a_form_without_an_exact_rewrite_is_only_explained(
    body: str, message: str
) -> None:
    source = _program(body)
    result = geno.check(source)
    assert message in result.diagnostics[0].message
    assert all(not d.fixes for d in result.diagnostics)
    assert geno.fix(source).source == source


def test_a_comment_in_the_form_is_kept() -> None:
    source = _program("let xs = [1]\nlet ys = [0, // zero\n    ...xs]\nreturn 1")
    assert _first(source).fixes == ()


def test_an_inner_function_is_one_error() -> None:
    """Its `end func` does not close the function around it."""
    source = _program(
        "func twice(x: Int)\n    return x * 2\nend func\n"
        "func half(x: Int) -> Int\n    return x / 2\nend func\nreturn twice(half(4))"
    )
    result = geno.check(source)
    assert ["'twice'" in d.message for d in result.diagnostics] == [True, False]
    fixed = geno.fix(source)
    assert fixed.check.ok
    assert geno.run(fixed.source).value == 4


@pytest.mark.parametrize(
    "following",
    [
        "func main() -> Int",
        "export func other() -> Int",
        '@untested("reads")\nfunc other() -> Int',
    ],
)
def test_a_definition_below_an_open_function_asks_for_its_end(following: str) -> None:
    source = (
        "func one() -> Int\n    example () -> 1\n    return 1\n"
        f"{following}\n    example () -> 1\n    return 1\nend func\n"
    )
    diagnostic = _first(source)
    assert "The 'func' on line 1 has no 'end func'" in diagnostic.message
    fixed = apply_fix(source, diagnostic.fixes[0])
    assert fixed.startswith(
        "func one() -> Int\n    example () -> 1\n    return 1\nend func\n"
    )
    assert geno.fix(source).check.ok


def test_a_block_without_its_end_is_named_before_the_function() -> None:
    source = (
        "func one() -> Int\n    example () -> 1\n    if true then\n        return 1\n"
        "func main() -> Int\n    return 1\nend func\n"
    )
    assert "The 'if' on line 3 has no 'end if'" in _first(source).message


def test_an_impl_for_a_type_with_arguments_is_one_error() -> None:
    result = geno.check(
        "type Queue[T] = Queue(items: List[T])\n\n"
        "trait Container\n    func size(self) -> Int\nend trait\n\n"
        "impl Container for Queue[T]\n    func size(self) -> Int\n"
        "        return 1\n    end func\nend impl\n"
    )
    (diagnostic,) = result.diagnostics
    assert "as in func size[T](value: Queue[T])" in diagnostic.message


def test_geno_forms_that_look_alike_still_check() -> None:
    source = _program(
        "let is = 1\n"
        "let xs = [v for v in [1, 2, 3] if if v > 1 then true else false end if]\n"
        "let o = Some(Some(2))\n"
        "let f = fn(a: Int) -> a\n"
        "if is == 1 then f(is) else f(2) end if\n"
        "return xs.length() + o.unwrap().unwrap()"
    )
    assert geno.check(source).ok
