"""Diagnostics carry the fix a tool can apply (milestone M9, pillar P7)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

import geno
from geno.cli import _util
from geno.cli.check import fix_file
from geno.diagnostics import (
    Diagnostic,
    ErrorCode,
    Fix,
    Severity,
    TextEdit,
    apply_fix,
    apply_fixes,
    replace_fix,
)
from geno.tokens import SourceLocation

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _program(body: str) -> str:
    return (
        "type Point = Pt(x: Int)\n"
        "func main() -> Unit\n"
        "    let x = 2\n"
        f"    {body}\n"
        "end func\n"
        "type Ring = Ring(radius: Int)\n"
    )


@pytest.mark.parametrize(
    ("body", "message", "title"),
    [
        ("let mut y = 1", "no 'let mut'", "Use 'var'"),
        ("let y = True", "Booleans are lowercase", "Change 'True' to 'true'"),
        ('let s = "a" ++ "b"', "'++' is not an operator", "Change '++' to '+'"),
        ("if x > 1\n        print(1)\n    end if", "Expected 'then'", "Add 'then'"),
        ("for z in [1]\n        print(z)\n    end for", "Expected 'do'", "Add 'do'"),
        (
            "if x > 1 then\n        print(1)\n    elif x < 0 then\n"
            "        print(2)\n    end if",
            "'else if', not 'elif'",
            "Change 'elif' to 'else if'",
        ),
        (
            'print(substring("abc", 0, 2))',
            "use named arguments",
            "Name the arguments",
        ),
        ("let n = lenght([1])", "Did you mean 'length'?", "Change 'lenght'"),
        ("let n = [1].lenght()", "Did you mean 'length'?", "Change 'lenght'"),
        ('let t: Strin = "a"', "Did you mean 'String'?", "Change 'Strin'"),
        ("let p = Pnt(1)", "Did you mean 'Pt'?", None),
        ("let p = Rign(1)", "Did you mean 'Ring'?", "Change 'Rign'"),
        ("print(lengthh)", "Did you mean 'length'?", "Change 'lengthh'"),
        ("print(Pt(1).width)", "Unknown field 'width'", None),
        ("print(Pt(1).xx)", "Did you mean 'x'?", None),
        ("print(Ring(1).raduis)", "Did you mean 'radius'?", "Change 'raduis'"),
        (
            'print(contains_substring("ab", "b"))',
            "was removed in Geno 0.6",
            "Change 'contains_substring' to 'string_contains'",
        ),
        ("print(x > 1 && x < 3)", "Geno writes 'and', not '&&'", "Change '&&'"),
        ("print(x > 1 || x < 3)", "Geno writes 'or', not '||'", "Change '||'"),
        ("print(!(x > 1))", "Geno writes 'not', not '!'", "Change '!' to 'not'"),
        ("# a note", "Geno writes '//', not '#'", "Change '#' to '//'"),
        (
            "let n = match Some(x) with\n        | Some(v) => v\n"
            "        | None -> 0\n    end match",
            "Geno writes '->', not '=>'",
            "Change '=>' to '->'",
        ),
        ("let y: Option[Int] = null", "Geno has no 'null'", "Change 'null' to 'None'"),
        ("if x > 1:\n        print(1)\n    end if", "Expected 'then'", "Change ':'"),
        ("for z in [1]:\n        print(z)\n    end for", "Expected 'do'", "Change ':'"),
        (
            "if x > 1 then\n        print(1)\n    else:\n        print(2)\n    end if",
            "'else' with no ':'",
            "Remove ':'",
        ),
        ("if x > 1 then\n        print(1)\n    end", "after 'end'", "Write 'end if'"),
        (
            "print([1].map(lambda v: v + 1))",
            "not 'lambda x: body'",
            "Write 'fn(v) ->'",
        ),
        ("print(len([1]))", "Did you mean 'length'?", "Change 'len' to 'length'"),
        ("print([1].size())", "Did you mean 'length'?", "Change 'size' to 'length'"),
        ("print(str(x))", "Did you mean 'to_string'?", "Change 'str'"),
        ('print("a".upper())', "Did you mean 'to_upper'?", "Change 'upper'"),
        ("print(xx + 1)", "Did you mean 'x'?", None),
        ("let count = 1\n    print(cuont + 1)", "Did you mean 'count'?", "Change"),
    ],
)
def test_a_diagnostic_carries_a_fix_that_resolves_it(body, message, title) -> None:
    source = _program(body)
    result = geno.check(source)
    assert not result.ok
    diagnostic = result.diagnostics[0]
    assert message in diagnostic.message
    if title is None:
        assert diagnostic.fixes == ()
        return
    assert diagnostic.fixes[0].title.startswith(title)
    fixed = geno.check(apply_fix(source, diagnostic.fixes[0]))
    assert fixed.ok, [d.message for d in fixed.diagnostics]


def test_a_misspelled_method_is_reported_at_its_name() -> None:
    diagnostic = geno.check(_program("print([1].lenght())")).diagnostics[0]
    assert (diagnostic.location.line, diagnostic.location.column) == (4, 15)


def test_fixes_serialize_with_their_diagnostic() -> None:
    diagnostic = geno.check(_program("let n = lenght([1])")).diagnostics[0]
    assert diagnostic.to_dict()["fixes"] == [
        {
            "title": "Change 'lenght' to 'length'",
            "edits": [
                {
                    "start": {"line": 4, "column": 13},
                    "end": {"line": 4, "column": 19},
                    "text": "length",
                }
            ],
        }
    ]


def test_a_mixed_named_and_positional_call_gets_no_fix() -> None:
    diagnostic = geno.check(
        _program('print(substring("abc", start: 0, 2))')
    ).diagnostics[0]
    assert diagnostic.fixes == ()


def test_overlapping_fixes_are_applied_once() -> None:
    first = Fix("a", (TextEdit(1, 1, 1, 4, "xyz"),))
    overlapping = Fix("b", (TextEdit(1, 2, 1, 3, "q"),))
    later = Fix("c", (TextEdit(1, 5, 1, 5, "!"),))
    assert apply_fixes("abc def", [first, overlapping, later]) == ("xyz !def", 2)


def test_unsorted_edits_at_both_ends_of_a_multiline_replacement() -> None:
    fixes = [
        Fix("after", (TextEdit(2, 2, 2, 2, ">"),)),
        Fix("span", (TextEdit(1, 2, 2, 2, "X"), TextEdit(1, 2, 1, 2, "<"))),
        Fix("empty", ()),
    ]
    assert apply_fixes("🍐ab\r\ncd", fixes) == ("🍐<X>d", 3)


def test_conflicting_insertions_skip_whole_fixes_in_input_order() -> None:
    first = Fix("first", (TextEdit(1, 3, 1, 3, "Z"),))
    both = Fix("both", (TextEdit(1, 1, 1, 2, "X"), TextEdit(1, 3, 1, 3, "A")))
    inside = Fix("inside", (TextEdit(1, 2, 1, 4, "Y"),))
    later = Fix("later", (TextEdit(1, 1, 1, 2, "B"),))
    assert apply_fixes("abc", [first, both, inside, later]) == ("BbZc", 2)
    assert apply_fixes("abc", [both, first, inside, later]) == ("XbAc", 1)


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        ((TextEdit(1, 4, 1, 2, "!"),), "abc!bc"),
        ((TextEdit(1, 0, 1, 1, "!"),), "ab!abc"),
        ((TextEdit(1, 3, 1, 99, "!"),), "ab!"),
        ((TextEdit(1, 1, 1, 3, "X"), TextEdit(1, 2, 1, 4, "Y")), "X"),
    ],
)
def test_unusual_edits_keep_reverse_slice_semantics(edits, expected) -> None:
    assert apply_fixes("abc", [Fix("one", edits)]) == (expected, 1)


def test_replacement_retains_string_subclass_concatenation() -> None:
    class Marked(str):
        def __radd__(self, prefix):
            return prefix + "<" + str(self) + ">"

    fix = Fix("mark", (TextEdit(1, 1, 1, 2, Marked("X")),))
    assert apply_fixes("abc", [fix]) == ("<X>bc", 1)


def test_rejected_overlap_never_slices_with_invalid_coordinates() -> None:
    first = Fix("first", (TextEdit(1, 3, 1, 5, "x"),))
    # The second edit sorts first by position but loses by fix priority.
    invalid = Fix("invalid", (TextEdit(1, 1.5, 1, 4, "y"),))
    assert apply_fixes("abcde", [first, invalid]) == ("abxe", 1)
    with pytest.raises(TypeError):
        apply_fixes("abcde", [invalid])


def test_geno_check_fix_applies_every_fix(tmp_path: Path) -> None:
    path = tmp_path / "fixme.geno"
    path.write_text(
        "type Point = Point(x: Int)\n\n"
        "func main() -> Unit\n"
        "    let mut total = 0\n"
        "    let ok = True\n"
        "    if total > 1\n"
        '        print(substring("abc", 0, 2))\n'
        "    end if\n"
        "    print([1].lenght())\n"
        "    total = total + Piont(1).x\n"
        "end func\n",
        encoding="utf-8",
    )

    def geno_check(*flags: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "geno", "check", *flags, str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            cwd=_REPO_ROOT,
        )

    before = geno_check()
    assert before.returncode == 1
    advice = f"fix: Use 'var' (`geno check --fix {path.as_posix()}` applies it)"
    assert advice in before.stderr

    fixed = geno_check("--fix")
    assert fixed.returncode == 0, fixed.stderr
    assert "Applied 6 fixes" in fixed.stdout
    assert "Type check passed" in fixed.stdout
    assert path.read_text(encoding="utf-8") == (
        "type Point = Point(x: Int)\n\n"
        "func main() -> Unit\n"
        "    var total = 0\n"
        "    let ok = true\n"
        "    if total > 1 then\n"
        '        print(substring(text: "abc", start: 0, stop: 2))\n'
        "    end if\n"
        "    print([1].length())\n"
        "    total = total + Point(1).x\n"
        "end func\n"
    )


def test_a_missing_keyword_is_reported_where_it_belongs() -> None:
    """At the end of the `if` line, not at the first token of the next."""
    diagnostic = geno.check(
        _program("if x > 1\n        print(1)\n    end if")
    ).diagnostics[0]
    assert (diagnostic.location.line, diagnostic.location.column) == (4, 13)


def test_a_bare_end_is_reported_at_the_end() -> None:
    source = _program("if x > 1 then\n        print(1)\n    end")
    diagnostic = geno.check(source).diagnostics[0]
    assert diagnostic.message == (
        "Expected 'if' after 'end': this block closes with 'end if'"
    )
    assert (diagnostic.location.line, diagnostic.location.column) == (6, 5)


def test_end_and_its_keyword_share_a_line() -> None:
    """A bare `end` before a line that starts with `if` is not `end if`."""
    source = _program(
        "if x > 1 then\n        print(1)\n    end\n    if x > 2 then\n"
        "        print(2)\n    end if"
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert "after 'end'" in diagnostic.message
    assert geno.check(apply_fix(source, diagnostic.fixes[0])).ok


@pytest.mark.parametrize(
    ("header", "fixed"),
    [
        ("if x > 1 /* a\n        b */", "if x > 1 then /* a\n        b */"),
        ("if x > /* a */ 1 /* b */ // c", "if x > /* a */ 1 then /* b */ // c"),
        ('if "a" == """b\nc"""', 'if "a" == """b\nc""" then'),
        ('if "a" == f"{"//"}" // c', 'if "a" == f"{"//"}" then // c'),
    ],
)
def test_a_missing_keyword_goes_after_the_last_token(header: str, fixed: str) -> None:
    source = _program(f"{header}\n        print(1)\n    end if")
    result = geno.fix(source)
    assert result.source == source.replace(header, fixed)
    assert (result.applied, result.check.ok) == (1, True)


_LOOP = """\
func f(xs: List[Int]) -> Int
    example [1] -> 1
    var t = 0
    for x in xs do
        if x > 0 then
            t += x
        end if
    end for
    return t
end func
"""


@pytest.mark.parametrize(
    ("right", "written"),
    [
        # A block without its `end`: the next one lines up with a block around it.
        ("        end if\n    end for\n", "    end for\n"),
        ("        end if\n    end for\n", "    end\n"),
        # The wrong word, or none, on the line of the block it closes.
        ("        end if\n", "        end for\n"),
        ("    end for\n", "    end while\n"),
        ("    end for\n", "    end\n"),
        ("end func\n", "end\n"),
    ],
)
def test_the_indentation_tells_a_missing_end_from_a_wrong_one(
    right: str, written: str
) -> None:
    source = _LOOP.replace(right, written)
    assert source != _LOOP
    result = geno.fix(source)
    assert result.source == _LOOP
    assert result.check.ok


def test_a_missing_end_names_its_block() -> None:
    diagnostic = geno.check(_LOOP.replace("        end if\n", "")).diagnostics[0]
    assert diagnostic.message == (
        "The 'if' on line 5 has no 'end if': write it before this 'end for'"
    )
    assert (diagnostic.location.line, diagnostic.location.column) == (7, 5)


def test_missing_ends_of_nested_blocks_are_added_innermost_first() -> None:
    body = (
        "while x > 1 do\n        for y in [x] do\n            if y > 1 then\n"
        "                print(y)\n"
    )
    ends = "            end if\n        end for\n    end while"
    assert geno.fix(_program(body + "    end while")).source == _program(body + ends)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        # `print(2)` may or may not belong to the `if`.
        (
            "if x > 1 then\n        print(1)\n    print(2)",
            "The 'if' on line 4 has no 'end if'",
        ),
        ("for y in [x] do if y > 1 then print(y) end for", "not 'end for'"),
        # One `end if` too many, rather than an `end func`.
        (
            "if x > 1 then\n        print(1)\n    end if\n    end if\n    print(2)",
            "not 'end if'",
        ),
        ("let k = fn(y: Int) do\n        return y", "The 'fn' has no 'end fn'"),
    ],
)
def test_an_end_that_could_go_elsewhere_carries_no_fix(body: str, message: str) -> None:
    diagnostic = geno.check(_program(body)).diagnostics[0]
    assert message in diagnostic.message
    assert diagnostic.fixes == ()


def test_a_missing_return_type_is_reported_on_the_signature() -> None:
    source = "func double(n: Int)\n    example 2 -> 4\n    return n * 2\nend func\n"
    diagnostic = geno.check(source).diagnostics[0]
    assert "Function 'double' needs a return type" in diagnostic.message
    assert (diagnostic.location.line, diagnostic.location.column) == (1, 20)
    assert diagnostic.fixes[0].title == "Add '-> Int'"
    assert apply_fix(source, diagnostic.fixes[0]).startswith(
        "func double(n: Int) -> Int\n"
    )


def test_an_implicit_return_gets_a_return() -> None:
    source = "func double(n: Int) -> Int\n    example 2 -> 4\n    n * 2\nend func\n"
    diagnostic = geno.check(source).diagnostics[0]
    assert "ends with a value it does not return" in diagnostic.message
    assert diagnostic.location.line == 3
    fixed = apply_fix(source, diagnostic.fixes[0])
    assert "    return n * 2\n" in fixed
    assert geno.check(fixed).ok


_LEVEL = "type Level = Low | High(n: Int)\n\nfunc value(level: Level) -> Int\n"


@pytest.mark.parametrize(
    ("body", "fixed", "where"),
    [
        (
            "match level with\n    | Low -> 1\n    | High(n) -> n * 2\nend match",
            "return match level with\n    | Low -> 1\n    | High(n) -> n * 2\nend match",
            "before the 'match'",
        ),
        (
            "if level == Low then\n    1\nelse if level == High(2) then\n    4\n"
            'else\n    panic("high")\nend if',
            "return if level == Low then\n    1\nelse if level == High(2) then\n    4\n"
            'else\n    panic("high")\nend if',
            "before the 'if'",
        ),
        (
            "match level with\n    | Low -> return 1\n    | High(n) ->\n"
            "        let m = n * 2\n        if m > 4 then\n            4\n"
            "        else\n            m\n        end if\nend match",
            "match level with\n    | Low -> return 1\n    | High(n) ->\n"
            "        let m = n * 2\n        if m > 4 then\n            return 4\n"
            "        else\n            return m\n        end if\nend match",
            "before each value",
        ),
    ],
)
def test_a_final_match_or_if_of_values_gets_a_return(
    body: str, fixed: str, where: str
) -> None:
    def program(lines: str) -> str:
        return (
            f"{_LEVEL}    example Low -> 1\n    example High(2) -> 4\n"
            + "".join(f"    {line}\n" for line in lines.split("\n"))
            + "end func\n"
        )

    (diagnostic,) = geno.check(program(body)).diagnostics
    assert "Function 'value' ends with a value it does not return" in diagnostic.message
    assert where in diagnostic.message
    assert apply_fix(program(body), diagnostic.fixes[0]) == program(fixed)
    assert geno.check(program(fixed)).ok


@pytest.mark.parametrize(
    "body",
    [
        "if level == Low then\n        1\n    end if",
        'match level with\n        | Low -> 1\n        | High(_) -> "two"\n    end match',
    ],
)
def test_a_final_match_or_if_with_a_path_of_no_value_gets_no_fix(body: str) -> None:
    source = f"{_LEVEL}    example Low -> 1\n    {body}\nend func\n"
    (diagnostic,) = geno.check(source).diagnostics
    assert "may not return a value on all paths" in diagnostic.message
    assert diagnostic.fixes == ()


def test_a_final_expression_of_the_wrong_type_gets_no_return_fix() -> None:
    source = 'func f(n: Int) -> Int\n    example 2 -> 4\n    print("x")\nend func\n'
    diagnostic = geno.check(source).diagnostics[0]
    assert "may not return a value on all paths" in diagnostic.message
    assert diagnostic.fixes == ()


@pytest.mark.parametrize(
    ("body", "hint"),
    [
        # Two parameters one edit away: the hint names one, no fix guesses.
        ("print(ab)", "Did you mean"),
        # Two edits away from a four-letter name: too far to apply blindly.
        ("print(nulx)", ""),
    ],
)
def test_an_ambiguous_correction_carries_no_fix(body: str, hint: str) -> None:
    source = (
        "func f(aa: Int, bb: Int) -> Int\n    example 1, 2 -> 1\n    return aa\n"
        f"end func\n\nfunc main() -> Unit\n    let aa = 1\n    let bb = 2\n    {body}\n"
        "end func\n"
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert hint in diagnostic.message
    assert diagnostic.fixes == ()


def test_diagnostics_do_not_depend_on_the_hash_seed() -> None:
    """Names tied for the nearest are suggested in alphabetical order; a set's
    order changes with every process."""
    source = (
        "func f(cat: Int, hat: Int, bat: Int) -> Int\n    example 1, 2, 3 -> 1\n"
        "    return cat\nend func\n\nfunc main() -> Unit\n    let cat = 1\n"
        "    let hat = 3\n    let bat = 2\n    print(rat)\n"
        "    print(f(rat: 1, mat: 2, hat: 3))\nend func\n"
    )
    script = "import geno, sys\nfor d in geno.check(sys.argv[1]).diagnostics: print(d.message)"
    outputs = {
        subprocess.run(
            [sys.executable, "-c", script, source],
            env={**os.environ, "PYTHONHASHSEED": str(seed)},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in range(4)
    }
    [output] = outputs
    assert output.splitlines()[0] == "Undefined variable: rat. Did you mean 'bat'?"


def test_a_transposition_is_one_edit() -> None:
    """`lenght` is nearer `length` than `height`, though both are two
    substitutions away."""
    source = (
        "func height(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n\n"
        "func main() -> Unit\n    print(lenght([1]))\nend func\n"
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert "Did you mean 'length'?" in diagnostic.message
    assert diagnostic.fixes[0].title == "Change 'lenght' to 'length'"


_CALLS = """\
type Row = Row(name: String, n: Int)

func mix(x: Int, y: Int, on: Bool) -> Int
    example 1, 2, true -> 3
    return x + y
end func

func join(a: String, b: String, c: String) -> String
    example "a", "b", "c" -> "abc"
    return a + b + c
end func

func area(width: Int, height: Int) -> Int
    example 1, 2 -> 2
    return width * height
end func

func main() -> Unit
    let n = 3
    let widht = 2
    let height = 4
    let row = Row("a", 1)
    {body}
end func
"""


@pytest.mark.parametrize(
    ("written", "fixed"),
    [
        ("print(mix(-1, n, true))", "print(mix(x: -1, y: n, on: true))"),
        (
            "print(mix((1 + 2) * 3, ~n, not true))",
            "print(mix(x: (1 + 2) * 3, y: ~n, on: not true))",
        ),
        (
            'print(join(f"{n}", (f"b"), "c"))',
            'print(join(a: f"{n}", b: (f"b"), c: "c"))',
        ),
        ('print(f"{mix(-1, (n), true)}")', 'print(f"{mix(x: -1, y: (n), on: true)}")'),
        (
            'print({ row with name = f"{n}" })',
            'print(row with (name: f"{n}"))',
        ),
        ('print(Row { name: f"{n}", n: -n })', 'print(Row(name: f"{n}", n: -n))'),
        # The label of a shorthand argument is not the misspelled name.
        ("print(area(width:, height:))", "print(area(width: widht, height:))"),
        ("print(area(width :, height:))", "print(area(width : widht, height:))"),
        (
            'let nmae = "z"\n    print(Row(name:, n:))',
            'let nmae = "z"\n    print(Row(name: nmae, n:))',
        ),
        (
            'let nmae = "z"\n    print(row with (name:))',
            'let nmae = "z"\n    print(row with (name: nmae))',
        ),
    ],
)
def test_a_fix_writes_around_the_whole_expression(written: str, fixed: str) -> None:
    result = geno.fix(_CALLS.replace("{body}", written))
    assert result.check.ok, [d.message for d in result.check.diagnostics]
    assert f"    {fixed}\n" in result.source


def test_an_implicit_f_string_return_gets_a_return() -> None:
    result = geno.fix(
        'func label(k: Int) -> String\n    example 1 -> "n 1"\n    f"n {k}"\nend func\n'
    )
    assert result.check.ok, result.source
    assert '    return f"n {k}"\n' in result.source


@pytest.mark.parametrize(
    "body",
    [
        "let x = path",
        "print(list)",
        "print(length(string))",
        "print(slice(list:, start: 1, stop: 3))",
        "print(String)",
    ],
)
def test_a_name_that_is_no_qualifier_is_not_a_module(body: str) -> None:
    source = _program(body)
    result = geno.fix(source)
    assert not result.check.ok
    assert result.source == source


def test_a_module_name_before_a_dot_is_capitalized_and_imported() -> None:
    result = geno.fix(_program("print(math.sqrt(4.0))"))
    assert result.check.ok, result.source
    assert result.source.startswith("import Math\n")
    assert "print(Math.sqrt(4.0))" in result.source
    # `lits` is nearer, and List has no `total` to call.
    diagnostic = geno.check(
        _program("let lits = 1\n    print(list.total)")
    ).diagnostics[0]
    assert [fix.title for fix in diagnostic.fixes] == ["Change 'list' to 'lits'"]


@pytest.mark.parametrize(
    ("body", "fixed"),
    [
        ("print(5 |> Math.max(9))", "print(5 |> Math.max(9))"),
        ("print(5 |> Math.max)", "print(5 |> Math.max)"),
        ("print(5 |> [1].take(2))", "print(5 |> [1].take(2))"),
        ("print(5 |> [1].len(2))", "print(5 |> [1].len(2))"),
    ],
)
def test_a_pipeline_stage_is_not_called_twice(body: str, fixed: str) -> None:
    assert f"    {fixed}\n" in geno.fix(_program(body)).source


def _many_errors() -> dict[str, str]:
    """Programs whose errors are reported, and so fixed, one a round."""
    return {
        "lexer": _program("\n    ".join(["print(x > 1 && x < 3)"] * 40)),
        "one line": _program("print(" + "&&".join(["true"] * 40) + ")"),
        "parser": _program(
            "\n    ".join(["if x == 1 {\n        print(x)\n    }"] * 14)
        ),
    }


@pytest.mark.parametrize("name", list(_many_errors()))
def test_fixes_do_not_stop_after_ten_rounds(name: str, tmp_path: Path) -> None:
    source = _many_errors()[name]
    result = geno.fix(source)
    assert result.check.ok, [d.message for d in result.check.diagnostics]
    path = tmp_path / "Main.geno"
    path.write_text(source, encoding="utf-8")
    fix_file(str(path))
    assert path.read_text(encoding="utf-8") == result.source
    assert not geno.fix(source, max_rounds=3).check.ok


def test_fixes_that_undo_each_other_end() -> None:
    def check(text: str) -> geno.CheckResult:
        location = SourceLocation(1, 1, "<api>")
        other = "b" if text[0] == "a" else "a"
        fix = replace_fix(location, text[0], other)
        return geno.CheckResult(
            False,
            [
                Diagnostic(
                    ErrorCode.TYPE_MISMATCH,
                    "no",
                    Severity.ERROR,
                    location,
                    fixes=(fix,),
                )
            ],
        )

    assert geno.fix("a" * 9000, _check=check).applied == 1


def test_geno_fix_applies_fixes_until_none_is_left() -> None:
    source = _program("let mut y = True && x > 1\n    print(y)")
    result = geno.fix(source)
    assert result.check.ok, [d.message for d in result.check.diagnostics]
    assert result.applied == 3
    assert "    var y = true and x > 1\n" in result.source


def test_geno_fix_leaves_a_program_without_fixes_alone() -> None:
    source = _program("print(undefined_thing_here)")
    result = geno.fix(source)
    assert (result.source, result.applied, result.check.ok) == (source, 0, False)


def test_a_method_call_writing_three_arguments_names_them() -> None:
    source = (
        "func span(xs: List[Int], start: Int, stop: Int, step: Int) -> List[Int]\n"
        "    example [1, 2], 0, 2, 1 -> [1, 2]\n"
        "    return xs.slice(start, stop)\n"
        "end func\n\n"
        "func main() -> Unit\n"
        "    print([1, 2, 3].span(0, 2, 1))\n"
        "end func\n"
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert "name them" in diagnostic.message
    fixed = apply_fix(source, diagnostic.fixes[0])
    assert "[1, 2, 3].span(start: 0, stop: 2, step: 1)" in fixed
    assert geno.check(fixed).ok


@pytest.mark.parametrize(
    "call",
    [
        'print("abc".substring(0, 2))',
        'print("abc".replace("a", "b"))',
        "print([1, 2].fold(0, fn(acc, x) -> acc + x))",
        'print({"a": 1}.insert("b", 2))',
    ],
)
def test_two_arguments_after_a_receiver_stay_positional(call: str) -> None:
    result = geno.check(_program(call))
    assert result.ok, [d.message for d in result.diagnostics]


def test_geno_fix_leaves_errors_in_modules_alone() -> None:
    """A module's fix holds positions in the module, not in the source."""
    main = (
        "import Util\n\nfunc main() -> Unit\n"
        "    print(123456789)\n    print(f(1))\nend func\n"
    )
    util = (
        "export func f(n: Int) -> Int\n    example 1 -> 1\n"
        "    return lenght([n])\nend func\n"
    )
    result = geno.fix(main, modules={"Util": util})
    assert (result.source, result.applied) == (main, 0)
    assert "lenght" in result.check.diagnostics[0].message


# Panic examples (proposal 0017, 0.7 draft): an expected value written as a
# panic is E330, whose fix writes the `panics` form.


def _divider(example: str, preamble: str = "") -> str:
    return (
        f"{preamble}func safe_div(a: Int, b: Int) -> Int\n"
        "    example 6, 3 -> 2\n"
        f"    {example}\n"
        "    return a / b\n"
        "end func\n"
    )


def _usage(example: str) -> str:
    return (
        "func usage() -> String\n"
        f"    {example}\n"
        '    panic("not implemented")\n'
        "end func\n"
    )


@pytest.mark.parametrize(
    ("source", "written", "title", "fixed_line"),
    [
        (
            _divider("example 1, 0 -> panics"),
            "example 1, 0 panics",
            "Write 'panics'",
            "    example 1, 0 panics",
        ),
        (
            _divider('example 1, 0 -> panics "division"'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            _divider("example 1, 0 -> panic"),
            "example 1, 0 panics",
            "Write 'panics'",
            "    example 1, 0 panics",
        ),
        (
            _divider('example 1, 0 -> panic("division")'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            _divider('example 1, 0 -> panic(message: "division")'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            # Spacing around the arrow does not matter: one space is left.
            _divider('example 1, 0->panic("division")'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            _divider('example 1, 0   ->   panic("division")'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        # Redundant parentheses belong to the expected value the fix replaces.
        (
            _divider('example 1, 0 -> (panic("division"))'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            _divider('example 1, 0 -> panic(("division"))'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            _divider('example 1, 0 -> ( ( panic( ( "division" ) ) ) )'),
            'example 1, 0 panics "division"',
            "Write 'panics \"division\"'",
            '    example 1, 0 panics "division"',
        ),
        (
            _divider("example 1, 0 -> (panic)"),
            "example 1, 0 panics",
            "Write 'panics'",
            "    example 1, 0 panics",
        ),
        (
            _divider("example 1, 0 -> (panics)"),
            "example 1, 0 panics",
            "Write 'panics'",
            "    example 1, 0 panics",
        ),
        (
            _usage('example -> (panic("not implemented"))'),
            'example () panics "not implemented"',
            "Write '() panics \"not implemented\"'",
            '    example () panics "not implemented"',
        ),
        (
            # The message is written back as the literal it was.
            _divider('example 1, 0 -> panic("say \\"no\\"\\t\\\\")'),
            'example 1, 0 panics "say \\"no\\"\\t\\\\"',
            'Write \'panics "say \\"no\\"\\t\\\\"\'',
            '    example 1, 0 panics "say \\"no\\"\\t\\\\"',
        ),
        (
            # The inputs keep their grouping.
            _divider("example (1 + 2) * 3, 0 -> panics"),
            "example (1 + 2) * 3, 0 panics",
            "Write 'panics'",
            "    example (1 + 2) * 3, 0 panics",
        ),
        (
            _usage("example -> panics"),
            "example () panics",
            "Write '() panics'",
            "    example () panics",
        ),
        (
            _usage('example -> panic("not implemented")'),
            'example () panics "not implemented"',
            "Write '() panics \"not implemented\"'",
            '    example () panics "not implemented"',
        ),
        (
            _usage('example () -> panic("not implemented")'),
            'example () panics "not implemented"',
            "Write 'panics \"not implemented\"'",
            '    example () panics "not implemented"',
        ),
    ],
)
def test_an_expected_panic_gets_a_fix_to_the_panics_form(
    source: str, written: str, title: str, fixed_line: str
) -> None:
    result = geno.check(source)
    [diagnostic] = result.diagnostics
    assert diagnostic.code is geno.ErrorCode.TYPE_EXAMPLE_PANIC_FORM
    assert diagnostic.message == (
        f"An example that expects a panic is written without an arrow: {written}"
    )
    # Reported at the arrow.
    example_line = source.split("\n")[diagnostic.location.line - 1]
    assert example_line.lstrip().startswith("example") and "panic" in example_line
    assert diagnostic.location.column == example_line.index("->") + 1
    assert [fix.title for fix in diagnostic.fixes] == [title]
    fixed = apply_fix(source, diagnostic.fixes[0])
    assert fixed_line in fixed.split("\n")
    assert geno.check(fixed).ok

    # geno.fix() applies it and the result checks clean.
    result = geno.fix(source)
    assert result.check.ok, [d.message for d in result.check.diagnostics]
    assert (result.source, result.applied) == (fixed, 1)


def test_the_e330_fix_edits_serialize() -> None:
    source = _divider('example 1, 0 -> panic("division")')
    [diagnostic] = geno.check(source).diagnostics
    assert diagnostic.to_dict()["fixes"] == [
        {
            "title": "Write 'panics \"division\"'",
            # One edit, from the end of the inputs to the end of the expected
            # value, so it covers any parentheses around the call or message.
            "edits": [
                {
                    "start": {"line": 3, "column": 17},
                    "end": {"line": 3, "column": 38},
                    "text": ' panics "division"',
                },
            ],
        }
    ]


def test_the_old_panic_typo_fix_is_never_offered() -> None:
    """0.6 offered E301 "Did you mean 'panic'?" with a fix to `panic`."""
    result = geno.check(_divider("example 1, 0 -> panics"))
    assert [d.code for d in result.diagnostics] == [
        geno.ErrorCode.TYPE_EXAMPLE_PANIC_FORM
    ]
    titles = [fix.title for d in result.diagnostics for fix in d.fixes]
    assert "Change 'panics' to 'panic'" not in titles


def test_a_non_literal_panic_message_gets_no_fix() -> None:
    source = _divider('example 1, 0 -> panic(to_string(1) + " left")')
    [diagnostic] = geno.check(source).diagnostics
    assert diagnostic.code is geno.ErrorCode.TYPE_EXAMPLE_PANIC_FORM
    assert diagnostic.fixes == ()
    assert "example 1, 0 panics" in diagnostic.message
    assert "string literal" in diagnostic.message
    assert geno.fix(source).applied == 0


def test_an_arrow_starting_its_line_gets_no_fix() -> None:
    """Removing it would put `panics` on another line than the inputs."""
    source = _divider('example 1, 0\n        -> panic("division")')
    [diagnostic] = geno.check(source).diagnostics
    assert diagnostic.code is geno.ErrorCode.TYPE_EXAMPLE_PANIC_FORM
    assert diagnostic.fixes == ()


@pytest.mark.parametrize(
    "preamble, example",
    [
        # The program's own `panic` is a function like any other.
        (
            "func panic(code: Int) -> Int\n    example 1 -> 1\n    return code\n"
            "end func\n\n",
            "example 6, 0 -> panic(3)",
        ),
        (
            'func panic(text: String) -> Int\n    example "a" -> 1\n'
            "    return 1\nend func\n\n",
            'example 6, 0 -> panic("a")',
        ),
        # A `panics` value in scope keeps `-> panics` a value example.
        ("let panics = 0\n\n", "example 0, 1 -> panics"),
        (
            "func panics() -> Int\n    example () -> 0\n    return 0\nend func\n\n",
            "example 0, 1 -> panics()",
        ),
    ],
)
def test_a_programs_own_panic_or_panics_is_not_diagnosed(
    preamble: str, example: str
) -> None:
    result = geno.check(_divider(example, preamble))
    assert result.ok, [d.message for d in result.diagnostics]


def test_a_message_after_a_panics_value_is_still_e330() -> None:
    """A value example has no message, so `-> panics "m"` is always the form."""
    source = _divider('example 0, 1 -> panics "m"', "let panics = 0\n\n")
    [diagnostic] = geno.check(source).diagnostics
    assert diagnostic.code is geno.ErrorCode.TYPE_EXAMPLE_PANIC_FORM
    assert 'example 0, 1 panics "m"' in diagnostic.message


def test_geno_check_fix_rewrites_every_arrow_form(tmp_path: Path) -> None:
    path = tmp_path / "panics.geno"
    path.write_text(
        "func safe_div(a: Int, b: Int) -> Int\n"
        "    example 6, 3 -> 2\n"
        '    example 1, 0 -> panic("division")\n'
        "    example 2, 0 -> panic\n"
        '    example 3, 0 -> panics "zero"\n'
        "    example 4, 0 -> panics\n"
        '    example 5, 0 -> (panic("zero"))\n'
        '    example 6, 0 -> panic(("zero"))\n'
        "    return a / b\n"
        "end func\n\n"
        "func usage() -> String\n"
        "    example -> panics\n"
        '    panic("not implemented")\n'
        "end func\n",
        encoding="utf-8",
    )
    fixed = subprocess.run(
        [sys.executable, "-m", "geno", "check", "--fix", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=_REPO_ROOT,
    )
    assert fixed.returncode == 0, fixed.stderr
    assert "Applied 7 fixes" in fixed.stdout
    assert path.read_text(encoding="utf-8") == (
        "func safe_div(a: Int, b: Int) -> Int\n"
        "    example 6, 3 -> 2\n"
        '    example 1, 0 panics "division"\n'
        "    example 2, 0 panics\n"
        '    example 3, 0 panics "zero"\n'
        "    example 4, 0 panics\n"
        '    example 5, 0 panics "zero"\n'
        '    example 6, 0 panics "zero"\n'
        "    return a / b\n"
        "end func\n\n"
        "func usage() -> String\n"
        "    example () panics\n"
        '    panic("not implemented")\n'
        "end func\n"
    )


@pytest.mark.parametrize(
    ("source", "code", "title", "fixed_line"),
    [
        (
            _usage("example panics"),
            geno.ErrorCode.PARSE_EXPECTED_TOKEN,
            "Write 'example () panics'",
            "    example () panics",
        ),
        (
            _usage('example panics "not implemented"'),
            geno.ErrorCode.PARSE_EXPECTED_TOKEN,
            "Write 'example () panics'",
            '    example () panics "not implemented"',
        ),
        (
            _divider('example 1, 0 panics ""'),
            geno.ErrorCode.PARSE_INVALID_SYNTAX,
            "Remove the empty message",
            "    example 1, 0 panics",
        ),
    ],
)
def test_a_misspelled_panics_example_gets_a_parse_fix(
    source: str, code: geno.ErrorCode, title: str, fixed_line: str
) -> None:
    [diagnostic] = geno.check(source).diagnostics
    assert diagnostic.code is code
    assert diagnostic.fixes[0].title == title
    result = geno.fix(source)
    assert result.check.ok, [d.message for d in result.check.diagnostics]
    assert fixed_line in result.source.split("\n")


def test_cli_check_fix_of_a_directory_fixes_the_projects_own_files(tmp_path):
    call = "    return total(1, x, 3)\n"
    total = (
        "export func total(a: Int, b: Int, c: Int) -> Int\n"
        "    example 1, 2, 3 -> 6\n    return a + b + c\nend func\n"
    )
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\nfiles = ["Main", "sub/Lib"]\n'
        '[dependencies.dep]\ngit = "https://example.test/x"\n'
    )
    main = tmp_path / "Main.geno"
    lib = tmp_path / "sub" / "Lib.geno"
    installed = tmp_path / "geno_modules" / "dep" / "Dep.geno"
    for path in (lib, installed):
        path.parent.mkdir(parents=True)
    main.write_text(
        "import Lib\nimport Dep\nfunc main() -> Unit\n"
        "    print(total(1, 2, 3))\n    print(lib(2) + dep(2))\nend func\n"
    )
    function = "export func {0}(x: Int) -> Int\n    example 2 -> 6\n{1}end func\n"
    lib.write_text(total + function.format("lib", call))
    installed.write_text(function.format("dep", "    return x\n"))

    def geno_check(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "geno", "check", *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(_REPO_ROOT)},
        )

    # A file is the only one edited, and the advice names the one with the error.
    result = geno_check("--fix", "Main.geno")
    assert result.returncode == 1
    advice = "fix: Name the arguments (`geno check --fix sub/Lib.geno` applies it)"
    assert "Applied 0 fixes to Main.geno" in result.stdout
    assert advice in result.stderr
    assert call in lib.read_text()

    result = geno_check("--fix", ".")
    assert result.returncode == 0, result.stderr
    assert "Applied 2 fixes to ." in result.stdout
    assert "print(total(a: 1, b: 2, c: 3))" in main.read_text()
    assert "return total(a: 1, b: x, c: 3)" in lib.read_text()

    # An installed package is left alone, and nobody is told to edit it.
    broken = function.format("dep", "    return [x].lenght()\n")
    installed.write_text(broken)
    result = geno_check("--fix", ".")
    assert result.returncode == 1
    assert "Applied 0 fixes to ." in result.stdout
    assert result.stderr.endswith("fix: Change 'lenght' to 'length'\n")
    assert installed.read_text() == broken


def test_the_advice_names_a_windows_file_so_that_cmd_reads_it(monkeypatch):
    class WindowsPath(PureWindowsPath):
        @classmethod
        def cwd(cls) -> WindowsPath:
            return cls("C:/app")

        def is_file(self) -> bool:
            return True

    monkeypatch.setattr(_util, "Path", WindowsPath)
    error = SimpleNamespace(
        fixes=[Fix("Use 'var'", ())],
        location=SourceLocation(1, 1, "C:\\app\\sub\\Lib.geno"),
    )
    note = _util._fix_note(error, indent="  ")
    assert note == "\n  fix: Use 'var' (`geno check --fix sub/Lib.geno` applies it)"
