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
            "func twice(n: Int) -> Int {\n    example 1 -> 2\n    return n * 2\n}",
            "no braces",
            "Remove '{'",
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


@pytest.mark.parametrize(
    ("body", "fixed"),
    [
        # The bound keeps its grouping when `+ 1` is added to it.
        (
            "for i in 0..=x & 3 do\n        print(i)\n    end for",
            "for i in range(0, (x & 3) + 1) do\n        print(i)\n    end for",
        ),
        (
            "for i in 0..=x - 1 do\n        print(i)\n    end for",
            "for i in range(0, x - 1 + 1) do\n        print(i)\n    end for",
        ),
        # The whole message goes inside panic(...).
        (
            'if x < 0 then\n        raise "bad " + to_string(x) // why\n    end if',
            'if x < 0 then\n        panic("bad " + to_string(x)) // why\n    end if',
        ),
        (
            'if x < 0 then raise "bad" + f"{x}" end if',
            'if x < 0 then panic("bad" + f"{x}") end if',
        ),
        # `not` binds more loosely than `==`, and needs spaces around it.
        ("print(true == !xs.is_empty())", "print(true == (not xs.is_empty()))"),
        ("let a = x>1&&x<3||x==2", "let a = x>1 and x<3 or x==2"),
        (
            "if!xs.is_empty() then\n        print(1)\n    end if",
            "if not xs.is_empty() then\n        print(1)\n    end if",
        ),
        ("print!(x)", "print(x)"),
        ("let f = || x\n    print(f())", "let f = fn() -> x\n    print(f())"),
        ("let f = ||x\n    print(f())", "let f = fn() -> x\n    print(f())"),
        ("print 1e-5", "print(1e-5)"),
        ("print 1.5E+3 // c", "print(1.5E+3) // c"),
        # A statement after `;` moves to a line of its own.
        (
            "let a = 1; let b = 2;  print(a + b); // c",
            "let a = 1\n    let b = 2\n    print(a + b) // c",
        ),
        (
            "let f = fn(y: Int) do print(y); return y end fn\n    print(f(1))",
            "let f = fn(y: Int) do print(y) return y end fn\n    print(f(1))",
        ),
        ("if x > 0 then print(x); end if", "if x > 0 then print(x) end if"),
        (
            "match (x, x) with\n        case (1, y) => print(y)\n"
            "        case _ => print(2)\n    end match",
            "match (x, x) with\n        | (1, y) -> print(y)\n"
            "        | _ -> print(2)\n    end match",
        ),
        (
            "match x:\n        case 1:\n            print(1)\n"
            "        case _: print(2)\n    end match",
            "match x with\n        | 1 ->\n            print(1)\n"
            "        | _ -> print(2)\n    end match",
        ),
        (
            "let y = match x with\n        case 1 -> 10\n        case _: 20\n"
            "    end match\n    print(y)",
            "let y = match x with\n        | 1 -> 10\n        | _ -> 20\n"
            "    end match\n    print(y)",
        ),
        (
            "print(match x with | 1 -> 10 case _ -> 20 end match)",
            "print(match x with | 1 -> 10 | _ -> 20 end match)",
        ),
        (
            "if (x == 1) then\n        print(1)\n    elif (x == 2):\n"
            "        print(2)\n    end if",
            "if (x == 1) then\n        print(1)\n    else if (x == 2) then\n"
            "        print(2)\n    end if",
        ),
        (
            "if x == 1 then\n        print(1)\n    elsif let Some(y) = xs.get(0) then\n"
            "        print(y)\n    end if",
            "if x == 1 then\n        print(1)\n    else if let Some(y) = xs.get(0) then\n"
            "        print(y)\n    end if",
        ),
    ],
)
def test_a_fix_reads_the_code_around_it(body: str, fixed: str) -> None:
    result = geno.fix(_program(body))
    assert result.source == _program(fixed)
    assert result.check.ok, [d.message for d in result.check.diagnostics]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("for i in 0..x step 2 do\n        print(i)\n    end for", "range operator"),
        ('raise "bad %d" % x', "Geno has no 'raise'"),
        ('raise "bad" from x', "Geno has no 'raise'"),
        ("print(x!)", "no '!' after a name or a value"),
        ("print(true == !xs.contains(1))", "as in a == (not b)"),
        ("let f = || { x }", "fn() -> body, not || body"),
        # Without the `;` these would be `x(1, 2)` and `x - 1`.
        ("let a = x; (1, 2)", "'(' continues the statement before it"),
        ("let a = x;\n    -1", "'-' continues the statement before it"),
    ],
)
def test_no_fix_is_offered_where_it_would_be_wrong(body: str, message: str) -> None:
    diagnostic = _first(_program(body))
    assert message in diagnostic.message
    assert diagnostic.fixes == ()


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


def test_two_propagations_on_a_lambda_line_are_not_a_ternary() -> None:
    result = geno.check(
        "func f(x: Int) -> Option[Int]\n"
        "    example 1 -> Some(1)\n"
        "    let k = fn() do f(x)? f(x)? let y: Int = f(x)? return Some(y) end fn\n"
        "    return Some(1)\n"
        "end func\n"
    )
    assert result.ok, [d.message for d in result.diagnostics]


@pytest.mark.parametrize(
    "value",
    ["x > 0 ? 1 : 2", "x > 0 ? x > 1 ? 1 : 2 : 3", "x > 0\n        ? 1\n        : 2"],
)
def test_a_ternary_is_named_however_it_is_laid_out(value: str) -> None:
    diagnostic = _first(_program(f"let y = {value}"))
    assert "no '? :' operator" in diagnostic.message


@pytest.mark.parametrize("name", ["case", "elif", "elsif"])
def test_a_variable_named_like_a_keyword_can_start_a_statement(name: str) -> None:
    source = (
        "func main() -> Unit\n"
        f"    var {name} = 1\n"
        f"    {name} += 1\n"
        f"    {name} |> print\n"
        f"    {name}\n"
        f"    let k = fn() do {name} let y: Int = 2 return y end fn\n"
        f"    match {name} with\n"
        f"        | 1 -> {name} |> print | 2 -> print(k())\n"
        "        | _ -> print(0)\n"
        "    end match\n"
        "end func\n"
    )
    result = geno.check(source)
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


@pytest.mark.parametrize(
    ("example", "fixed"),
    [
        ('example greet("Ann") -> "Hello Ann"', 'example ("Ann") -> "Hello Ann"'),
        ('example greet("A", 2) -> "Hello A"', 'example ("A", 2) -> "Hello A"'),
    ],
)
def test_an_example_written_as_a_call_drops_the_name(example: str, fixed: str) -> None:
    params = "name: String" if "2)" not in example else "name: String, n: Int = 1"
    source = (
        f"func greet({params}) -> String\n"
        f"    {example}\n"
        '    return f"Hello {name}"\n'
        "end func\n"
    )
    diagnostic = _first(source)
    assert "inputs alone, without the function name" in diagnostic.message
    assert (diagnostic.location.line, diagnostic.location.column) == (2, 13)
    repaired = apply_fix(source, diagnostic.fixes[0])
    assert fixed in repaired
    assert geno.check(repaired).ok


def test_an_example_calling_another_function_is_an_input() -> None:
    source = (
        "func double(n: Int) -> Int\n"
        "    example (2) -> 4\n"
        "    return n * 2\n"
        "end func\n"
        "func twice(n: Int) -> Int\n"
        "    example double(1) -> 4\n"
        "    return double(n)\n"
        "end func\n"
    )
    assert geno.check(source).ok


_BRACED = """\
func sign(x: Int) -> Int {
    example (1) -> 1
    if x > 0 {
        return 1
    } else if x < 0 {
        return -1
    } else {
        return 0
    }
}

func total(xs: List[Int]) -> Int {
    example ([1, 2]) -> 3
    var t = 0
    for x in xs {
        t = t + x
    }
    while t > 100 {
        t = t - 1
    }
    return t
}
"""


def test_braced_blocks_are_rewritten_to_end_keywords() -> None:
    result = geno.fix(_BRACED)
    assert geno.check(result.source).ok, result.source
    assert "if x > 0 then" in result.source
    assert "    else if x < 0 then\n" in result.source
    assert "    else\n        return 0\n    end if\n" in result.source
    assert "for x in xs do" in result.source
    assert "    end while\n" in result.source
    assert result.source.rstrip().endswith("end func")


_VARIANTS = """\
type State = Ready | Done | At(x: Int)

func f(s: State, o: Option[Int], n: Int) -> Int
    example Done, None, 1 -> 1
    var count = 0
    {body}
    return count
end func
"""


@pytest.mark.parametrize(
    ("header", "fixed"),
    [
        ("if s == Done {", "if s == Done then"),
        ("if o == None {", "if o == None then"),
        ("if n > 0 and\n        s != Ready {", "if n > 0 and\n        s != Ready then"),
        ("while count < 1 and s == Done {", "while count < 1 and s == Done do"),
        # A record literal in the header still becomes a constructor call.
        ("if s == At { x: 1 } {", "if s == At(x: 1) then"),
        ("if s == At { x = 1 } then", "if s == At(x: 1) then"),
        ("if [s].contains(At { x = 1 }) {", "if [s].contains(At(x: 1)) then"),
    ],
)
def test_a_brace_after_a_variant_opens_the_block(header: str, fixed: str) -> None:
    body = f"{header}\n        count = 1\n    }}"
    result = geno.fix(_VARIANTS.replace("{body}", body))
    assert result.check.ok, result.source
    assert f"    {fixed}\n        count = 1\n    end " in result.source


@pytest.mark.parametrize(
    ("body", "fixed"),
    [
        ("n++", "n += 1"),
        ("n ++  // next", "n += 1  // next"),
        ("n++;", "n += 1"),
        ("if n > 0 then n++ end if", "if n > 0 then n += 1 end if"),
        ("if n > 0 then\n        ++n\n    end if", "if n > 0 then\n        n += 1\n"),
        # No fix: `+` alone would read the next line, or drop the increment.
        ("++n", None),
        ("print(n++)", None),
        ("print(++n)", None),
        ("xs[0]++", None),
        ("let m = n++", None),
    ],
)
def test_an_increment_never_becomes_an_addition(body: str, fixed) -> None:
    source = (
        "func main() -> Unit\n    let xs = array_new(1, 0)\n    var n = 0\n"
        f"    {body}\n    print(n)\nend func\n"
    )
    assert "Geno has no '++'" in _first(source).message
    result = geno.fix(source)
    if fixed is None:
        assert result.source == source
    else:
        assert result.check.ok, result.source
        assert f"    {fixed}" in result.source


@pytest.mark.parametrize(
    ("body", "fixed"),
    [
        # Read as `n - -print(n)`, so these are type errors.
        ("n--\n    print(n)", "n -= 1\n    print(n)"),
        ("n --  // next\n    print(n)", "n -= 1  // next\n    print(n)"),
        ("n--\n    if n > 0 then print(n) else print(0) end if", "n -= 1\n    if"),
        ("xs[0]--\n    print(n)", None),
        ("let m = n--\n    print(n)", None),
        # And these are parse errors.
        ("n--\n    n = 3", "n -= 1\n    n = 3"),
        ("n--\n    n += 3", "n -= 1\n    n += 3"),
        ("n--\n    let m = 3", "n -= 1\n    let m = 3"),
        ("n--\n    if n > 0 then print(n) end if", "n -= 1\n    if n > 0"),
        (
            "while n > 0 do\n        n--\n    end while",
            "while n > 0 do\n        n -= 1",
        ),
        ("if n > 0 then n-- end if", "if n > 0 then n -= 1 end if"),
        ("n--;", "n -= 1"),
        ("xs[0]--\n    n = 3", None),
        ("print(n--)", None),
        # Each of several is a statement of its own.
        ("n--\n    n--\n    print(n)", "n -= 1\n    n -= 1\n    print(n)"),
        ("n--\n    n--\n    n = 3", "n -= 1\n    n -= 1\n    n = 3"),
        # No fix: `n -= 1 + 1` would subtract 2.
        ("n-- + 1\n    print(n)", None),
        ("let m = n--\n    n = 3", None),
        ("n = n--\n    n += 3", None),
        ("n += n--\n    xs[0] = 3", None),
    ],
)
def test_a_decrement_is_reported_where_it_is_written(body: str, fixed) -> None:
    source = (
        "func main() -> Unit\n    let xs = array_new(1, 0)\n    var n = 5\n"
        f"    {body}\nend func\n"
    )
    error = _first(source)
    assert "Geno has no '--'" in error.message
    assert "--" in source.splitlines()[error.location.line - 1]
    result = geno.fix(source)
    if fixed is None:
        assert result.source == source
    else:
        assert result.check.ok, result.source
        assert f"    {fixed}" in result.source


@pytest.mark.parametrize(
    ("expression", "value"),
    [
        ("a--b", 7),
        ("a - -b", 7),
        ("a -- b", 7),
        ("a---b", 3),
        ("--a", 5),
        ("a--\n        b", 7),
        ("a -\n        -b", 7),
        ("a\n        - -b", 7),
        ("[a][0]--\n        b", 7),
    ],
)
def test_two_minus_signs_still_subtract_a_negative(expression: str, value: int) -> None:
    source = (
        "func f(a: Int, b: Int) -> Int\n    example 5, 2 -> "
        f"{value}\n    return {expression}\nend func\n"
        "func main() -> Int\n    return f(5, 2)\nend func\n"
    )
    assert geno.check(source).ok
    assert geno.run(source).value == value


@pytest.mark.parametrize(
    ("literal", "fixed"),
    [
        ("f'v {m[\"a\"]}'", 'f"v {m["a"]}"'),
        ("f'{{x}} {name}'", 'f"{"{"}x} {name}"'),
        ("f'say \"{name}\"'", 'f"say \\"{name}\\""'),
        ("'{\"a\"} {name}'", '"{\\"a\\"} {name}"'),
        ('`v ${m["a"]}`', 'f"v {m["a"]}"'),
        ("`${m['a']}`", 'f"{m["a"]}"'),
        ("`{name} is ${name}`", 'f"{"{"}name} is {name}"'),
        ('`{"id": ${name}}`', 'f"{"{"}\\"id\\": {name}}"'),
        # Not split into text and expressions with certainty: no fix.
        ("`${`x`}`", None),
        ("`\\${name}`", None),
        ('`${ {"a": 1}["a"] }`', None),
        ("f'{m['a']}'", None),
        ("tag`x`", None),
    ],
)
def test_a_foreign_quote_keeps_its_expressions_and_braces(literal: str, fixed) -> None:
    source = (
        'func main() -> Unit\n    let m = {"a": 1}\n    let name = "Al"\n'
        f"    print({literal})\nend func\n"
    )
    result = geno.fix(source)
    if fixed is None:
        assert result.source == source
    else:
        assert result.check.ok, result.source
        assert f"    print({fixed})\n" in result.source


def test_a_literal_brace_prints_as_the_template_did() -> None:
    source = (
        'func main() -> String\n    let name = "Al"\n    return `{name} is ${name}`\n'
        "end func\n"
    )
    assert geno.run(geno.fix(source).source).value == "{name} is Al"


@pytest.mark.parametrize(
    ("written", "fixed"),
    [
        (
            "    if x > 0 {\n        return 1\n    }\n    else {\n        return 2\n    }\n",
            "    if x > 0 then\n        return 1\n    else\n        return 2\n    end if\n",
        ),
        (
            "    if x > 0\n    {\n        return 1\n    }\n    else\n    {\n"
            "        return 2\n    }\n",
            "    if x > 0\n    then\n        return 1\n    else\n        return 2\n"
            "    end if\n",
        ),
        (
            "    if x > 0 {\n        return 1\n    } // a\n    else /* b */ {\n"
            "        return 2\n    }\n",
            "    if x > 0 then\n        return 1\n     // a\n    else /* b */ \n"
            "        return 2\n    end if\n",
        ),
    ],
)
def test_braces_around_else_convert_wherever_the_line_breaks(
    written: str, fixed: str
) -> None:
    head = "func f(x: Int) -> Int\n    example 1 -> 1\n"
    result = geno.fix(f"{head}{written}end func\n")
    assert result.source == f"{head}{fixed}end func\n"
    assert result.check.ok, [d.message for d in result.check.diagnostics]


@pytest.mark.parametrize(
    ("body", "message", "title"),
    [
        (
            "print x",
            "Arguments go in parentheses: write print(...)",
            "Write print(...)",
        ),
        ('print "hi"', "Arguments go in parentheses", "Write print(...)"),
        ("let y = Some x\n    print(y)", "write Some(...)", "Write Some(...)"),
        ("let a = 1 let b = 2", "Each statement goes on its own line", None),
        ("return x x", "two statements on one line", None),
        (
            "if x == 1 then\n        print(x)\n    elsif x == 2 then\n"
            "        print(x)\n    end if",
            "Geno writes 'else if', not 'elsif'",
            "Change 'elsif' to 'else if'",
        ),
        (
            "if x <> 1 then\n        print(x)\n    end if",
            "'!=' for 'not equal'",
            "Change '<>' to '!='",
        ),
        ("for (i = 0; i < x; i++) do\n    end for", "no C-style for loop", None),
        ("let y = x as Float", "no 'as' conversion", None),
        (
            "switch x\n    end switch",
            "Geno has no 'switch'",
            "Change 'switch' to 'match'",
        ),
        ("let y = new Point(x: 1)", "Geno has no 'new'", "Remove 'new'"),
    ],
)
def test_more_statement_habits(body: str, message: str, title) -> None:
    source = (
        "type Point = Point(x: Int)\n"
        "func main() -> Unit\n"
        "    let x = 2\n"
        f"    {body}\n"
        "end func\n"
    )
    diagnostic = _first(source)
    assert message in diagnostic.message
    assert [fix.title for fix in diagnostic.fixes] == ([title] if title else [])


def test_a_call_without_parentheses_is_fixed() -> None:
    result = geno.fix("func main() -> Unit\n    let x = 2\n    print x\nend func\n")
    assert "    print(x)\n" in result.source


def test_one_line_blocks_still_parse() -> None:
    source = (
        "func f(x: Int) -> Int\n"
        "    example (1) -> 1\n"
        "    if x > 0 then return 1 end if\n"
        "    for (a, b) in [(1, 2)] do print(a) end for\n"
        "    return 0\n"
        "end func\n"
    )
    assert geno.check(source).ok


def test_a_one_line_block_may_hold_several_statements() -> None:
    source = (
        "func call(f: (Int) -> Int) -> Int\n"
        "    example (fn(y: Int) do let z = y return z end fn) -> 1\n"
        "    if f(1) > 0 then let a = 1 return a end if\n"
        "    return f(1)\n"
        "end func\n"
    )
    assert geno.check(source).ok, [d.message for d in geno.check(source).diagnostics]


_USES_SQRT = "\nfunc main() -> Unit\n    print(sqrt(4.0))\nend func\n"


@pytest.mark.parametrize(
    ("source", "message", "first_line"),
    [
        (
            "from Math import sqrt, abs" + _USES_SQRT,
            "import Math (sqrt, abs)",
            "import Math (sqrt, abs)",
        ),
        (
            "from math import sqrt as root, abs"
            + _USES_SQRT.replace("sqrt(4.0)", "root(4.0)"),
            "import Math (sqrt as root, abs)",
            "import Math (sqrt as root, abs)",
        ),
        ("import Math.sqrt" + _USES_SQRT, "import Math (sqrt)", "import Math (sqrt)"),
        (
            "import Math.*\nfunc main() -> Unit\n    print(Math.sqrt(4.0))\nend func\n",
            "write 'import Math'",
            "import Math",
        ),
        (
            "use Math\nfunc main() -> Unit\n    print(Math.sqrt(4.0))\nend func\n",
            "with 'import'",
            "import Math",
        ),
        (
            "pub func f() -> Int\n    example () -> 1\n    return 1\nend func\n",
            "'export', not 'pub'",
            "export func f() -> Int",
        ),
        (
            "func f() Int\n    example () -> 1\n    return 1\nend func\n",
            "return type after '->'",
            "func f() -> Int",
        ),
        (
            "func first<T>(xs: List[T]) -> Option[T]\n"
            "    example ([1]) -> Some(1)\n    return xs.first()\nend func\n",
            "type parameters in brackets",
            "func first[T](xs: List[T]) -> Option[T]",
        ),
    ],
)
def test_module_and_signature_habits_are_fixed(
    source: str, message: str, first_line: str
) -> None:
    assert message in _first(source).message
    result = geno.fix(source)
    assert result.check.ok, [d.message for d in result.check.diagnostics]
    assert result.source.splitlines()[0] == first_line


@pytest.mark.parametrize(
    "line",
    [
        "from Math import sqrt as Root",
        "from Math import sqrt abs",
        "from Math import (sqrt, abs)",
        "use Math::sqrt;",
    ],
)
def test_an_import_with_no_certain_rewrite_is_one_error_without_a_fix(
    line: str,
) -> None:
    diagnostics = geno.check(line + _USES_SQRT).diagnostics
    assert len(diagnostics) == 1
    assert diagnostics[0].fixes == ()


@pytest.mark.parametrize(
    "source",
    [
        "func f() -> Unit\n    for x in (",
        "func f() -> Unit\n    for x in [1, (",
        "func f() -> Unit\n    for x in 0..(n",
    ],
)
def test_an_unfinished_for_loop_at_the_end_of_the_file_is_an_error(source: str) -> None:
    """The range-operator lookahead stops at the end of the file, open brackets or not."""
    result = geno.check(source)
    assert not result.ok
    assert result.diagnostics[0].code.value.startswith("E2")


def test_a_function_named_switch_can_be_called() -> None:
    source = (
        "func switch(x: Int) -> Int\n    example (1) -> 1\n    return x\nend func\n\n"
        "func main() -> Unit with io\n    switch(1)\n"
        "    print(to_string(switch(2)))\nend func\n"
    )
    assert geno.check(source).ok


@pytest.mark.parametrize("opening", ["switch (x) {", "switch (x):"])
def test_a_c_style_switch_block_is_named(opening: str) -> None:
    source = f"func f(x: Int) -> Int\n    example (1) -> 1\n    {opening}\n    return x\nend func\n"
    diagnostic = geno.check(source).diagnostics[0]
    assert diagnostic.message.startswith("Geno has no 'switch'")
