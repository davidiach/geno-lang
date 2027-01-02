"""Misspelled keywords, constructors and fields, and reserved words as names.

A slip of the keys gets a fix. A reserved word gets a message that says so and
no second error where the parser goes on.
"""

from __future__ import annotations

import pytest

import geno

SHAPE = "type Shape = Circle(radius: Int) | Square(side: Int)\n"
POINT = "type Point = Point(width: Int, height: Int)\n"


def _main(body: str) -> str:
    lines = "\n".join(f"  {line}" for line in body.split("\n"))
    return f"func main() -> Unit\n{lines}\nend func\n"


def _messages(source: str) -> list[str]:
    return [error.message for error in geno.check(source).diagnostics]


@pytest.mark.parametrize(
    ("wrong", "right"),
    [
        ("lte x = 1\nprint(x)", "let x = 1\nprint(x)"),
        ("lte x: Int = 1\nprint(x)", "let x: Int = 1\nprint(x)"),
        ("vra x = 1\nx = 2\nprint(x)", "var x = 1\nx = 2\nprint(x)"),
        ("fi true then\n  print(1)\nend if", "if true then\n  print(1)\nend if"),
        (
            "fro x in [1, 2] do\n  print(x)\nend for",
            "for x in [1, 2] do\n  print(x)\nend for",
        ),
        (
            "fro (i, x) in [(1, 2)] do\n  print(i + x)\nend for",
            "for (i, x) in [(1, 2)] do\n  print(i + x)\nend for",
        ),
        ("whlie false do\n  print(1)\nend while", None),
        ("whlie (false) do\n  print(1)\nend while", None),
        # The `do` leaves no other reading, so a changed letter is fixed too.
        ("whike false do\n  print(1)\nend while", None),
        ("mtach 1 with\n  | _ -> print(1)\nend match", None),
        ("if true thne\n  print(1)\nend if", "if true then\n  print(1)\nend if"),
        (
            "for x in [1] od\n  print(x)\nend for",
            "for x in [1] do\n  print(x)\nend for",
        ),
        (
            "for x ni [1] do\n  print(x)\nend for",
            "for x in [1] do\n  print(x)\nend for",
        ),
        ("if true then\n  print(1)\nend fi", "if true then\n  print(1)\nend if"),
        ("if true then\n  print(1)\nedn if", "if true then\n  print(1)\nend if"),
        (
            "if true then\n  print(1)\nesle if false then\n  print(2)\nend if",
            "if true then\n  print(1)\nelse if false then\n  print(2)\nend if",
        ),
        (
            "if true then\n  print(1)\nesle\n  print(2)\nend if",
            "if true then\n  print(1)\nelse\n  print(2)\nend if",
        ),
        (
            "while true do\n  brek\nend while",
            "while true do\n  break\nend while",
        ),
        (
            "for x in [1] do\n  contiune\nend for",
            "for x in [1] do\n  continue\nend for",
        ),
        ("retrun", "return"),
        ("If true then\n  print(1)\nend if", "if true then\n  print(1)\nend if"),
    ],
)
def test_a_misspelled_statement_keyword_is_fixed(wrong: str, right: str | None) -> None:
    source = _main(wrong)
    result = geno.check(source)
    assert len(result.diagnostics) == 1, result.diagnostics
    assert "Did you mean" in result.diagnostics[0].message
    fixed = geno.fix(source)
    if right is not None:
        assert fixed.source == _main(right)
    assert geno.check(fixed.source).ok


@pytest.mark.parametrize(
    ("wrong", "right"),
    [
        ("retrun x", "return x"),
        ("retrun -x", "return -x"),
        ("retrun(x)", "return(x)"),
        ("Return x", "return x"),
        ("retrun [x, 1][0]", "return [x, 1][0]"),
        ("retrun [x][0]", "return [x][0]"),
    ],
)
def test_a_misspelled_return_is_fixed(wrong: str, right: str) -> None:
    program = "func f(x: Int) -> Int\n  example 0 -> 0\n  {}\nend func\n"
    fixed = geno.fix(program.format(wrong))
    assert fixed.source == program.format(right)
    assert geno.check(fixed.source).ok


@pytest.mark.parametrize(
    ("wrong", "right"),
    [
        ("fucn", "func"),
        ("Func", "func"),
        ("aysnc func", "async func"),
        ("exprot func", "export func"),
    ],
)
def test_a_misspelled_definition_keyword_is_fixed(wrong: str, right: str) -> None:
    program = '{} f() -> Int\n  example () -> 1\n  return 1\nend func\ntest "t"\n  assert true\nend test\n'
    source = program.format(wrong)
    assert len(_messages(source)) == 1
    assert geno.fix(source).source == program.format(right)


@pytest.mark.parametrize(
    ("wrong", "right"),
    [
        ("tpye A = A(x: Int)\n", "type A = A(x: Int)\n"),
        ("improt Math\n", "import Math\n"),
        ('tset "t"\n  assert true\nend test\n', 'test "t"\n  assert true\nend test\n'),
        (
            "trait T\n  fucn f(self: Self) -> Int\nend trait\n",
            "trait T\n  func f(self: Self) -> Int\nend trait\n",
        ),
        (
            "func f(x: Int) -> Int\n  exmaple 1 -> 1\n  return x\nend func\n",
            "func f(x: Int) -> Int\n  example 1 -> 1\n  return x\nend func\n",
        ),
        (
            "func f(x: Int) -> Int\n  requries x > 0\n  example 1 -> 1\n  return x\nend func\n",
            "func f(x: Int) -> Int\n  requires x > 0\n  example 1 -> 1\n  return x\nend func\n",
        ),
        (
            "func f(x: Int) -> Int\n  example 1 -> 1\n  return x\nedn func\n",
            "func f(x: Int) -> Int\n  example 1 -> 1\n  return x\nend func\n",
        ),
    ],
)
def test_a_misspelled_keyword_at_the_top_level_is_fixed(wrong: str, right: str) -> None:
    assert len(_messages(wrong)) == 1
    fixed = geno.fix(wrong)
    assert fixed.source == right
    assert geno.check(fixed.source).ok


def test_a_misspelled_return_of_an_empty_list_is_fixed() -> None:
    program = "func f(x: Int) -> List[Int]\n  example 0 -> []\n  {} []\nend func\n"
    assert geno.fix(program.format("retrun")).source == program.format("return")


def test_an_added_or_changed_letter_is_only_a_hint() -> None:
    for wrong, keyword in (("returns 1", "return"), ("set x = 1", "let")):
        source = _main(wrong)
        assert f"Did you mean '{keyword}'?" in _messages(source)[0]
        assert geno.fix(source).source == source


def test_a_call_without_parentheses_is_no_misspelled_keyword() -> None:
    for call in ("insert xs", "got x", "wait x", "sort xs", "foo x"):
        message = _messages(_main(call))[0]
        assert "Arguments go in parentheses" in message, call


def test_a_name_below_a_loop_without_do_is_no_misspelled_keyword() -> None:
    source = _main("var dp = 0\nfor x in [1]\n  dp = dp + x\nend for\nprint(dp)")
    assert "Expected 'do'" in _messages(source)[0]
    assert "for x in [1] do\n" in geno.fix(source).source


def test_a_name_that_is_declared_is_no_misspelled_keyword() -> None:
    assert geno.check(_main("let brek = 1\nbrek\nprint(brek)")).ok


def test_a_misspelled_keyword_is_suggested_only_where_a_statement_starts() -> None:
    message = _messages(_main("print(brek)"))[0]
    assert message == "Undefined variable: brek"


@pytest.mark.parametrize(
    ("source", "word"),
    [
        (_main("let type = 1\nprint(type)"), "type"),
        (_main("var end = 1\nend = 2"), "end"),
        (_main("for test in [1] do\n  print(test)\nend for"), "test"),
        (_main("let f = fn(type: Int) -> type\nprint(f(1))"), "type"),
        (_main("match 1 with\n  | type -> print(type)\nend match"), "type"),
        (_main("let (type, x) = (1, 2)\nprint(x)"), "type"),
        ("let example = 1\n", "example"),
        ("func test(x: Int) -> Int\n  return x\nend func\n", "test"),
        ("func f(type: Int) -> Int\n  return type\nend func\n", "type"),
        ("func f(x: Int, in: Int) -> Int\n  return x\nend func\n", "in"),
        ("type P = P(type: Int, name: String)\n", "type"),
        (POINT + "func f(p: Point) -> Int\n  return p.type\nend func\n", "type"),
        (POINT + "func f(p: Point) -> Int\n  return g(type: 1)\nend func\n", "type"),
    ],
)
def test_a_reserved_word_as_a_name_is_named_once(source: str, word: str) -> None:
    messages = _messages(source + 'test "t"\n  assert true\nend test\n')
    assert len(messages) == 1, messages
    assert messages[0].startswith(f"'{word}' is a reserved word and cannot be a name.")


def test_a_definition_after_a_reserved_name_is_still_checked() -> None:
    source = _main("let type = 1") + _main("let x =").replace("main", "g")
    messages = _messages(source)
    assert len(messages) == 2
    assert "reserved word" in messages[0]
    assert "Expected expression" in messages[1]


def test_a_reserved_word_as_a_map_key_is_quoted() -> None:
    source = _main('let m = { type: "a" }\nprint(m.size())')
    assert _messages(source) == ['A text key of a map goes in quotes: write "type"']
    fixed = geno.fix(source).source
    assert '{ "type": "a" }' in fixed
    assert geno.check(fixed).ok


@pytest.mark.parametrize(
    ("types", "wrong", "right"),
    [
        (
            POINT,
            "print(Point(widht: 1, height: 2))",
            "print(Point(width: 1, height: 2))",
        ),
        (
            POINT,
            "print(Point(wdth: 1, hieght: 2))",
            "print(Point(width: 1, height: 2))",
        ),
        (
            POINT,
            "let p = Point(1, 2)\nprint(p with (widht: 3))",
            "let p = Point(1, 2)\nprint(p with (width: 3))",
        ),
        (
            POINT,
            "match Point(1, 2) with\n  | Point(widht: w, ..) -> print(w)\nend match",
            "match Point(1, 2) with\n  | Point(width: w, ..) -> print(w)\nend match",
        ),
        (
            SHAPE,
            "match Circle(1) with\n  | Cirlce(r) -> print(r)\n  | Square(s) -> print(s)\nend match",
            "match Circle(1) with\n  | Circle(r) -> print(r)\n  | Square(s) -> print(s)\nend match",
        ),
        (
            "",
            "match Some(1) with\n  | Soem(x) -> print(x)\n  | None -> print(0)\nend match",
            "match Some(1) with\n  | Some(x) -> print(x)\n  | None -> print(0)\nend match",
        ),
    ],
)
def test_a_misspelled_field_or_constructor_is_fixed(
    types: str, wrong: str, right: str
) -> None:
    source = types + _main(wrong)
    written = [
        number
        for number, pair in enumerate(
            zip(source.split("\n"), (types + _main(right)).split("\n")), 1
        )
        if pair[0] != pair[1]
    ]
    errors = geno.check(source).diagnostics
    assert all("Did you mean" in error.message for error in errors)
    assert {error.location.line for error in errors} == set(written)
    fixed = geno.fix(source)
    assert fixed.source == types + _main(right)
    assert geno.check(fixed.source).ok


def test_an_unknown_field_or_constructor_lists_the_known_ones() -> None:
    source = (
        SHAPE
        + POINT
        + _main(
            "print(Point(w: 1, h: 2))\n"
            "match Circle(1) with\n"
            "  | Triangle(r) -> print(r)\n"
            "  | Square(size: s) -> print(s)\n"
            "  | _ -> print(0)\n"
            "end match"
        )
    )
    assert _messages(source) == [
        "Constructor Point has no field 'w'; its fields are: width, height",
        "Constructor Point has no field 'h'; its fields are: width, height",
        "Constructor Triangle does not belong to type Shape; "
        "its constructors are: Circle, Square",
        "Constructor Square has no field 'size'; its fields are: side",
    ]
    assert geno.fix(source).source == source


def test_a_field_that_is_given_already_is_not_suggested() -> None:
    source = POINT + _main("print(Point(width: 1, widht: 2))")
    message = _messages(source)[0]
    assert "Did you mean" not in message
    assert message.endswith("its fields are: width, height")
