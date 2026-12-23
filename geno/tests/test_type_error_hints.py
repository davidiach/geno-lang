"""Type errors made from other languages' habits name the Geno way out.

Each case is a program that a model or a person writes from habit. The
diagnostic keeps its usual first sentence and adds what to write instead;
where the rewrite is certain it carries a fix.
"""

from __future__ import annotations

import re

import pytest

import geno
from geno.diagnostics import apply_fix

_HEAD = (
    "func f(x: Int, xs: List[Int], s: String, fl: Float, m: Map[String, Int], "
    "o: Option[Int], r: Result[Int, String]) -> Result[Int, String]\n"
    '    example (1, [1], "a", 1.0, {}, None, Ok(1)) -> Ok(1)\n'
)


def _source(line: str) -> str:
    return f"{_HEAD}    {line}\n    return Ok(1)\nend func\n"


def _first(line: str):
    result = geno.check(_source(line))
    assert not result.ok
    return result.diagnostics[0]


@pytest.mark.parametrize(
    ("line", "phrase"),
    [
        ("let y = int(s)", "parse_int(s).unwrap_or(0)"),
        ("let y = float(s)", "parse_float(s).unwrap_or(0.0)"),
        ("let ys = xs.push(1)", "xs.append(value) returns a new list"),
        ('let y = xs.join(",")', "xs.map(to_string).join"),
        ("let y = xs.reduce(fn(a, b) -> a + b)", "folds with a starting value"),
        ("let ys = xs.iter().map(fn(a) -> a + 1)", "A List needs no iterator"),
        ("let q = xs.forEach(fn(a) -> a)", "for x in xs do"),
        ('let q = s.append("x")', "Strings join with +"),
        ('print("a", x)', 'print(f"{a} {b}")'),
        ("let y = s + 1", "to_string(...)"),
        ("for (k, v) in m do\n    end for", "m.entries()"),
        ("for c in s do\n    end for", "s.to_chars()"),
        ("for i in 5 do\n    end for", "range(0, n)"),
        ("x = 2", "var current = x"),
        ("xs[0] = 2", "xs.set_at(index: i, value: v)"),
        ("let v = o?", 'value.to_result("missing ...")?'),
    ],
)
def test_a_habit_gets_the_geno_spelling(line: str, phrase: str) -> None:
    assert phrase in _first(line).message


@pytest.mark.parametrize(
    ("line", "title", "fixed"),
    [
        ("let y = int(fl)", "Change 'int' to 'float_to_int'", "float_to_int(fl)"),
        ("let y = float(x)", "Change 'float' to 'int_to_float'", "int_to_float(x)"),
        ("let n = xs.length", "Add ()", "xs.length()"),
        ('let y = s.index("a")', "Change 'index' to 'index_of'", 's.index_of("a")'),
        ("let t = s.substr(1)", "Change 'substr' to 'substring'", "s.substring(1)"),
    ],
)
def test_a_certain_rewrite_carries_a_fix(line: str, title: str, fixed: str) -> None:
    diagnostic = _first(line)
    assert [fix.title for fix in diagnostic.fixes] == [title]
    assert fixed in apply_fix(_source(line), diagnostic.fixes[0])


def test_a_standard_module_used_without_import_gets_the_import() -> None:
    source = _source("let z = Math.abs(x)")
    diagnostic = geno.check(source).diagnostics[0]
    assert "add 'import Math'" in diagnostic.message
    fixed = apply_fix(source, diagnostic.fixes[0])
    assert fixed.startswith("import Math\n")
    assert geno.check(fixed).ok


def test_option_in_a_result_function_names_the_conversion_each_way() -> None:
    source = (
        "func f(r: Result[Int, String]) -> Option[Int]\n"
        "    example (Ok(1)) -> Some(1)\n"
        "    let v = r?\n"
        "    return Some(v)\n"
        "end func\n"
    )
    assert "value.to_option()?" in geno.check(source).diagnostics[0].message


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("let y = length(xs, 1)", "'length' expects 1 argument, but 2 were given"),
        (
            "let y = xs.count()",
            "Method 'count' expects 1 argument after the receiver, but 0 were given",
        ),
    ],
)
def test_arity_messages_count_in_words(line: str, message: str) -> None:
    assert _first(line).message.startswith(message)


def test_an_unknown_method_with_a_lambda_reports_only_the_method() -> None:
    result = geno.check(_source("let y = xs.reduce(fn(a, b) -> a + b)"))
    assert len(result.diagnostics) == 1


@pytest.mark.parametrize(
    ("line", "phrase", "title"),
    [
        ("let a = xs.len", "Geno calls it as a method: length()", "Write length()"),
        ("let a = s.size", "length()", "Write length()"),
        (
            "let a = String(x)",
            "Did you mean 'to_string'?",
            "Change 'String' to 'to_string'",
        ),
        ("let a = Int(s)", "parse_int(s).unwrap_or(0)", None),
        ("let a = Float(x)", "int_to_float", "Change 'Float' to 'int_to_float'"),
        ("let a = Int(fl)", "float_to_int", "Change 'Int' to 'float_to_int'"),
        (
            "let a = math.sqrt(fl)",
            "import Math, then write Math.name(...)",
            "Change 'math' to 'Math'",
        ),
        ('let a = s.padStart(3, "0")', "pad_left", "Change 'padStart' to 'pad_left'"),
        ("let a = o.isPresent()", "is_some", "Change 'isPresent' to 'is_some'"),
        ("let a = o.get()", "unwrap", "Change 'get' to 'unwrap'"),
    ],
)
def test_more_spellings_from_other_languages(line: str, phrase: str, title) -> None:
    diagnostic = _first(line)
    assert phrase in diagnostic.message
    assert [fix.title for fix in diagnostic.fixes] == ([title] if title else [])


def test_this_is_explained_and_fixed_inside_a_method() -> None:
    source = (
        "type Box = Box(width: Int)\n"
        "func width_of(self: Box) -> Int\n"
        "    example (Box(width: 2)) -> 2\n"
        "    return this.width\n"
        "end func\n"
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert "Geno has no 'this'" in diagnostic.message
    assert geno.check(apply_fix(source, diagnostic.fixes[0])).ok


def test_a_lower_case_module_is_capitalized_then_imported() -> None:
    result = geno.fix(_source("let a = math.sqrt(fl)"))
    assert result.source.startswith("import Math\n")
    assert "Math.sqrt(fl)" in result.source


def test_a_misspelled_parameter_name_is_suggested_once() -> None:
    source = (
        "func g(alpha: Int, beta: Int, gamma: Int) -> Int\n"
        "    example (1, 2, 3) -> 1\n"
        "    return g(alpha: 1, beta: 2, gama: 3)\n"
        "end func\n"
    )
    (diagnostic,) = geno.check(source).diagnostics
    assert diagnostic.message == (
        "Unknown parameter name: gama. Did you mean 'gamma'? "
        "The parameters are alpha, beta, gamma"
    )


def test_an_uninferrable_binding_shows_where_the_annotation_goes() -> None:
    source = "func main() -> Unit\n    var v = vec_new()\nend func\n"
    message = geno.check(source).diagnostics[0].message
    assert message.endswith("as in var v: Vec[Int] = ...")


@pytest.mark.parametrize(
    ("return_type", "example", "body", "phrase"),
    [
        ("Option[Int]", "Some(5)", "return 5", "Wrap the value in Some(...)"),
        ("Result[Int, String]", "Ok(5)", "return 5", "Wrap the value in Ok(...)"),
        ("Result[Int, String]", "Ok(5)", 'return "bad"', "Return an error as Err(...)"),
        ("Int", "5", 'return parse_int("5")', "The Option may be None"),
        (
            "Unit",
            "()",
            "return 5",
            "write 'return' alone, or declare one, as in -> Int",
        ),
        ("String", '"5"', "return 5", "Convert it with to_string(value)"),
    ],
)
def test_a_return_mismatch_names_the_usual_cure(
    return_type: str, example: str, body: str, phrase: str
) -> None:
    source = f"func f() -> {return_type}\n    example () -> {example}\n    {body}\nend func\n"
    assert phrase in geno.check(source).diagnostics[0].message


@pytest.mark.parametrize(
    ("line", "phrase"),
    [
        ("let y = o + 1", "The Option[Int] may be None"),
        ("let y = parse_int(s) + 1", "value.unwrap_or(default)"),
        ("let y: Int = o", "The Option may be None"),
        ("let q: Option[Int] = 5", "Wrap the value in Some(...)"),
        ("if o then\n    end if", "if let Some(v) = value then"),
        ("if x then\n    end if", "Compare it, as in value != 0"),
        ("while xs do\n    end while", "value.is_empty()"),
    ],
)
def test_option_and_condition_mismatches_name_the_cure(line: str, phrase: str) -> None:
    assert phrase in _first(line).message


def test_an_undeclared_effect_is_added_to_the_signature() -> None:
    source = (
        "func main() -> Unit with io\n"
        '    let t = fs_read_text("x.txt")\n'
        '    let u = http_fetch("http://x")\n'
        "end func\n"
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert [fix.title for fix in diagnostic.fixes] == ["Declare fs, http"]
    fixed = geno.fix(source)
    assert fixed.source.startswith("func main() -> Unit with io, fs, http\n")
    assert fixed.check.ok


_SHAPES = "type Shape = Circle(r: Float) | Square(s: Float) | Tri(a: Float)\n"


@pytest.mark.parametrize(
    ("source", "phrase"),
    [
        (
            _SHAPES + "func area(sh: Shape) -> Float\n"
            "    example (Circle(r: 1.0)) -> 3.0\n"
            "    match sh with\n"
            "    | Circle(r) -> return 3.0 * r * r\n"
            "    | Square(s) -> return s * s\n"
            "    end match\n"
            "end func\n",
            "Add an arm for each, as in '| Tri(_) -> ...', or a catch-all '| _ -> ...'",
        ),
        (
            'func f(x: Int) -> String\n    example (1) -> "one"\n'
            '    match x with\n    | 1 -> return "one"\n    end match\nend func\n',
            "requires a default arm: add '| _ -> ...' as the last arm",
        ),
        (
            "type Point = Point(x: Int, y: Int)\n"
            "func f(p: Point) -> Point\n"
            "    example (Point(x: 1, y: 2)) -> Point(x: 2, y: 2)\n"
            "    p.x = 2\n    return p\nend func\n",
            "Build an updated copy, as in p with (x: ...)",
        ),
        (
            "func f(x: Int) -> Int\n    example (1) -> 1\n"
            "    if x > 0 then\n        return 1\n    end if\nend func\n",
            "end it with a return, or give the last 'if' an 'else' that returns",
        ),
    ],
)
def test_structural_errors_name_what_to_add(source: str, phrase: str) -> None:
    assert phrase in geno.check(source).diagnostics[0].message


def test_an_option_compared_with_a_value_names_some() -> None:
    source = (
        "func f(o: Option[Int]) -> Bool\n"
        "    example (None) -> false\n"
        "    return o == 5\n"
        "end func\n"
    )
    message = geno.check(source).diagnostics[0].message
    assert message.endswith("Compare with Some(value), as in option == Some(5)")


@pytest.mark.parametrize(
    ("annotation", "replacement"),
    [
        ("Integer", "Int"),
        ("Long", "Int"),
        ("Boolean", "Bool"),
        ("Double", "Float"),
        ("Char", "String"),
        ("Dict[String, Int]", "Map[String, Int]"),
        ("HashMap[String, Int]", "Map[String, Int]"),
        ("Vector[Int]", "Vec[Int]"),
        ("Maybe[Int]", "Option[Int]"),
    ],
)
def test_another_languages_type_name_is_renamed(
    annotation: str, replacement: str
) -> None:
    source = f"func f(x: {annotation}) -> Int\n    example (1) -> 1\n    return 1\nend func\n"
    diagnostic = geno.check(source).diagnostics[0]
    assert diagnostic.message.startswith(
        f"Unknown type: '{annotation.split('[')[0]}'. Geno"
    )
    assert len(diagnostic.fixes) == 1
    assert f"x: {replacement})" in apply_fix(source, diagnostic.fixes[0])


@pytest.mark.parametrize(
    ("annotation", "phrase"),
    [
        ("Number", "Int for whole numbers or Float for decimals"),
        ("Either[String, Int]", "Result[T, E], the success type first"),
        ("Any", "use a type parameter, as in func f[T](x: T)"),
        ("Object", "use a type parameter"),
    ],
)
def test_a_type_name_with_no_single_rewrite_names_the_choice(
    annotation: str, phrase: str
) -> None:
    source = f"func f(x: {annotation}) -> Int\n    example (1) -> 1\n    return 1\nend func\n"
    diagnostic = geno.check(source).diagnostics[0]
    assert phrase in diagnostic.message
    assert diagnostic.fixes == ()


def test_void_and_none_returns_become_unit() -> None:
    for name in ("Void", "None"):
        source = f'func f(x: Int) -> {name} with io\n    example (1) -> ()\n    print("a")\nend func\n'
        fixed = geno.fix(source)
        assert "-> Unit with io" in fixed.source


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("let (n, x2) = nope(1)", "Undefined function: nope"),
        ("var (n, x2) = nope(1)", "Undefined function: nope"),
        ("let (n, x2) = (nope(1), None)", "Undefined function: nope"),
        ("let (n, x2) = (5, None)", "Cannot infer the element types"),
        ("let (n, x2) = 5", "requires a tuple type, got Int"),
        ("let (n, x2): Int = 5", "requires a tuple type, got Int"),
        ("let (n, x2) = (1, 2, 3)", "Tuple has 3 elements"),
        ("let (n, n2, x2) = (1, 2)", "Tuple has 2 elements"),
        ("let Pt(n, x2) = nope(1)", "Undefined function: nope"),
        ("let Pt(n, x2) = One(1)", "Constructor Pt does not belong to type One"),
        ("let One(n, x2) = One(1)", "Constructor One expects 1 fields, got 2"),
        ("let Pt(px: n, z: x2) = Pt(1, 2)", "Constructor Pt has no field 'z'"),
    ],
)
def test_a_wrong_destructuring_still_declares_its_names(
    statement: str, message: str
) -> None:
    source = (
        "type Pt = Pt(px: Int, py: Int)\ntype One = One(n: Int)\n"
        f"func main() -> Unit\n    let x = 100\n    {statement}\n"
        "    print(x2)\n    print(n + x)\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert message in error.message
    assert not error.fixes


@pytest.mark.parametrize(
    ("scrutinee", "pattern", "message"),
    [
        ("One(1)", "One(n, x2)", "Constructor One expects 1 fields, got 2"),
        ("One(1)", "Two(x2)", "Constructor Two does not belong to type One"),
        ("5", "Some(x2)", "Constructor pattern Some is not valid for type Int"),
        ("5", "[x2]", "List pattern used with non-list type: Int"),
        ("(1, 2)", "(n, m, x2)", "Tuple pattern expects 2 elements, got 3"),
        ("nope(1)", "[x2]", "Undefined function: nope"),
    ],
)
def test_a_wrong_pattern_still_declares_its_names(
    scrutinee: str, pattern: str, message: str
) -> None:
    source = (
        "type One = One(n: Int)\n"
        f"func main() -> Unit\n    let x = 100\n    match {scrutinee} with\n"
        f"        | {pattern} -> print(x2)\n        | _ -> print(x)\n"
        "    end match\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert message in error.message
    assert not error.fixes


@pytest.mark.parametrize("pattern", ["[x, ...r]", "(x, r)", "Some(x)", "3"])
def test_a_pattern_adds_no_error_to_a_type_nothing_decides(pattern: str) -> None:
    decode = (
        'func main() -> Unit\n    match json_decode("[3]") with\n'
        f"        | Ok({pattern}) -> print(1)\n        | Ok(_) -> print(2)\n"
        "        | Err(_) -> print(3)\n    end match\nend func\n"
    )
    (error,) = geno.check(decode).diagnostics
    assert "Cannot tell which type json_decode produces here" in error.message

    bound = (
        "func main() -> Unit\n    let n = None\n    match n with\n"
        f"        | Some({pattern}) -> print(1)\n        | _ -> print(2)\n"
        "    end match\nend func\n"
    )
    (error,) = geno.check(bound).diagnostics
    assert "Cannot infer a concrete type for 'let n'" in error.message


@pytest.mark.parametrize(
    "other",
    [
        'let y: Int = "s"',
        "let n = []\n    for (a, b) in n do\n        print(a)\n    end for",
    ],
)
def test_an_error_elsewhere_does_not_hide_a_pattern_on_an_undecided_type(
    other: str,
) -> None:
    source = (
        "func main() -> Unit\n    match None with\n"
        "        | Some([x]) -> print(1)\n        | _ -> print(2)\n"
        f"    end match\n    {other}\nend func\n"
    )
    pattern, unrelated = geno.check(source).diagnostics
    assert pattern.message == "List pattern used with non-list type: _"
    assert "in 'let y'" in unrelated.message or "for 'let n'" in unrelated.message


def test_a_pattern_in_a_lambda_adds_no_error_to_an_undecided_json_type() -> None:
    source = (
        "func main() -> Unit\n    print([1].map(fn(n) do\n"
        '        match json_decode("[3]") with\n'
        "            | Ok([x]) -> return n\n            | _ -> return 0\n"
        "        end match\n    end fn))\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert "Cannot tell which type json_decode produces here" in error.message


def test_a_pattern_on_an_undecided_type_is_reported_when_nothing_else_is() -> None:
    source = (
        "func main() -> Unit\n    match None with\n"
        "        | Some([x]) -> print(1)\n        | _ -> print(2)\n"
        "    end match\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert error.message == "List pattern used with non-list type: _"


@pytest.mark.parametrize(
    "statement",
    [
        "if nope(1) then print(1) end if",
        "while nope(1) do print(1) end while",
        "print(nope(1) and true)",
        "print(false or nope(1))",
        "print(not nope(1))",
        "print(-nope(1))",
        "print(~nope(1))",
        "print(1 & nope(1))",
        "print(nope(1).foo.bar)",
        "print([n for n in nope(1)])",
        "print([n for n in xs if nope(n)])",
        "print([p.x for p in nope(1)])",
        "match 1 with\n    | n when nope(n) -> print(n)\n    | _ -> print(0)\n    end match",
        "print(match 1 with | n when nope(n) -> n | _ -> 0 end match)",
        "print(xs[nope(1)])",
        "arr[nope(1)] = 1",
        "nope[0] = 1",
        "nope.x = 1",
        "nope.x += 1",
        "var q = nope(1)\n    q[0].x = 1",
        "print(nope(1) with (x: 2))",
        "print(range(nope(1)))",
        "print(Some(nope(1)).unwrap().foo)",
        "print(array_new(2, nope(1))[0].foo)",
        "print(map(nope(1), fn(n) -> n.foo))",
        "print(map(xs, fn(n) -> nope(n)))",
        "print(xs |> nope(fn(n) -> n + 1))",
        "print(xs |> nope(f: fn(n) -> n + 1))",
        "print(nope(1)(fn(n) -> n + 1))",
        "print(json_encode(nope(1)))",
        "print([nope(1)] |> json_encode)",
        "print(json_encode_pretty((1, nope(1)), 2))",
    ],
)
def test_an_undefined_name_is_the_only_error(statement: str) -> None:
    source = (
        "func main() -> Unit\n    let xs = [1, 2]\n    var arr = array_new(1, 0)\n"
        f"    print(xs)\n    {statement}\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert re.match(r"Undefined (function|variable): nope", error.message)


def test_conditions_of_a_contract_report_an_undefined_function_once() -> None:
    source = (
        "func f(x: Int) -> Int\n    requires nope1(x)\n    ensures nope2(result)\n"
        "    example 1 -> 1\n    return x\nend func\n"
        'test "t"\n    assert nope3(f(1))\nend test\n'
    )
    assert [error.message for error in geno.check(source).diagnostics] == [
        "Undefined function: nope1",
        "Undefined function: nope2",
        "Undefined function: nope3",
    ]


def test_unknown_methods_cause_no_errors_about_their_results() -> None:
    source = (
        "type Row = Row(n: Int)\nfunc main() -> Unit\n    let xs = [Row(3), Row(1)]\n"
        '    if xs.is_sorted() then print("sorted") end if\n'
        "    let ns = xs.select(fn(r) -> r.n)\n"
        "    print([n for n in xs.numbers()])\nend func\n"
    )
    assert [error.message for error in geno.check(source).diagnostics] == [
        f"Type List[Row] has no method '{name}'"
        for name in ("is_sorted", "select", "numbers")
    ]


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (
            'print([Left(1), Right("a"), Right(3)])',
            "List element type mismatch: expected Either[Int, String], "
            "got Either[_, Int]",
        ),
        ("n = None", "Type mismatch in assignment: expected Int, got Option[_]"),
        ("let y: Int = []", "declared type Int, but the value has type List[_]"),
        ("let (a, b): (Int, Int) = (None, 1)", "has type (Option[_], Int)"),
        ('print({"a": None, "b": 1})', "expected Option[_], got Int"),
        ("if None then print(1) end if", "must be Bool, got Option[_]"),
        ("print(None.foo)", "Unknown field 'foo' on type Option[_]"),
        ('print(None["a"])', "Cannot index into Option[_]"),
        ("for i in None do print(i) end for", "requires List or Array, got Option[_]"),
        ("return None", "Return type mismatch: expected Unit, got Option[_]"),
    ],
)
def test_messages_hide_the_type_names_the_checker_makes_up(
    statement: str, message: str
) -> None:
    source = (
        "type Either[L, R] = Left(value: L) | Right(value: R)\n"
        f"func main() -> Unit\n    var n = 1\n    {statement}\n    print(n)\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert message in error.message


def test_the_unknown_part_of_a_tuple_type_is_shown_as_unknown() -> None:
    source = "func main() -> Unit\n    print((nope(1), 1).bar)\nend func\n"
    assert [error.message for error in geno.check(source).diagnostics] == [
        "Undefined function: nope",
        "Unknown field 'bar' on type (_, Int)",
    ]


@pytest.mark.parametrize(
    ("use", "message"),
    [
        ("[1, 2].map(Changed)", "write Changed(...), or fn(n) -> Changed(n) where"),
        ("[1, 2].map(Some)", "Constructor Some takes 1 argument and is not a function"),
        ("Spot", "Constructor Spot takes 2 arguments and is not a function value"),
        ("5 |> Some", "Constructor Some takes 1 argument and is not a function value"),
    ],
)
def test_a_constructor_used_as_a_function_is_not_called_unknown(
    use: str, message: str
) -> None:
    source = (
        "type Signal = Changed(n: Int) | Change | Stop | Spot(x: Int, y: Int)\n"
        f"func main() -> Unit\n    print({use})\nend func\n"
    )
    (error,) = geno.check(source).diagnostics
    assert message in error.message
    # It is the right name: a similar one is not what the program means.
    assert not error.fixes


@pytest.mark.parametrize(
    ("stage", "message", "fixed"),
    [
        (
            'ages |> get("ann")',
            "Undefined variable: get. It is a method of Map[String, Int]: "
            "write value.get(...), or name its function here: map_get",
            None,
        ),
        ("[1, 2] |> get(0)", "or name its function here: list_get", None),
        ("5 |> get", "Undefined variable: get", None),
        ("0 |> get([1, 2], _)", "Undefined variable: get", None),
        ("Some(1) |> get", "Did you mean 'unwrap'?", "Some(1) |> unwrap"),
        ("[1, 2] |> len", "Did you mean 'length'?", "[1, 2] |> length"),
        (
            'ages |> has("ann")',
            "Did you mean 'map_contains_key'?",
            'ages |> map_contains_key("ann")',
        ),
        ("[1, 2] |> lenght", "Did you mean 'length'?", "[1, 2] |> length"),
        (
            'ages |> has(key: "ann")',
            "Did you mean 'map_contains_key'?",
            'ages |> map_contains_key(key: "ann")',
        ),
        ('ages |> get(key: "ann")', "or name its function here: map_get", None),
        ("0 |> get(list: [1, 2], index: _)", "Undefined variable: get", None),
        ('"ann" |> has(key: _, map: ages)', "Undefined variable: has", None),
    ],
)
def test_an_unknown_pipeline_stage_is_renamed_to_what_the_value_has(
    stage: str, message: str, fixed: str | None
) -> None:
    line = 'let ages = {"ann": 31}\n    print(ages)\n    print(%s)'
    source = _source(line % stage)
    (error,) = geno.check(source).diagnostics
    assert error.message.endswith(message)
    result = geno.fix(source)
    assert result.source == (source if fixed is None else _source(line % fixed))
    assert geno.check(result.source).ok is (fixed is not None)


_ITEM_MODULES = {
    module: f"export type Item = {module}(n: Int)\n"
    f"export func mk(n: Int) -> Item\n    example 1 -> {module}(1)\n"
    f"    return {module}(n)\nend func\n"
    f"export func use(x: Item) -> Int\n    example {module}(1) -> 1\n"
    "    return x.n\nend func\n"
    for module in ("Eu", "Us")
}


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("print(E.use(U.mk(1)))", "expected {}, got {}"),
        ("print(U.mk(1) |> E.use)", "function expects {}, got {}"),
        ("item = U.mk(1)", "Type mismatch in assignment: expected {}, got {}"),
        ("let x: Item = U.mk(1)", "type {}, but the value has type {}"),
        ("print([item, U.mk(1)])", "List element type mismatch: expected {}, got {}"),
        ("print(item == U.mk(1))", "Cannot compare {} with {}"),
        ("print(E.use(1))", "expected Item, got Int"),
        (
            "print(first(Box(item), Box(U.mk(1))))",
            "expected Box[{}], got Box[{}]",
        ),
        (
            'let x: (Item, Int) = (U.mk(1), "a")',
            "declared type ({}, Int), but the value has type ({}, String)",
        ),
        ("print(U.mk(1) in [item])", "'in' on List[Item] needs {}, got {}"),
        (
            "print(U.mk(1) in {item: 1})",
            "'in' on Map[Item, Int] needs {}, got {}",
        ),
    ],
)
def test_types_of_two_modules_with_one_name_are_told_apart(
    statement: str, message: str
) -> None:
    source = (
        "import Eu as E\nimport Us as U\nimport Eu (Item)\n"
        "type Box[T] = Box(item: T)\n"
        "func first[T](a: T, b: T) -> T\n    example 1, 2 -> 1\n    return a\nend func\n"
        f"func main() -> Unit\n    var item = E.mk(1)\n    {statement}\n"
        "    print(E.use(item))\nend func\n"
    )
    (error,) = geno.check(source, modules=_ITEM_MODULES).diagnostics
    names = "Item of module 'Eu'", "Item of module 'Us'"
    assert error.message.endswith(message.format(*names))


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "return Ok(parsed?)",
            "function returns Result[_, {}] but '?' propagates {}. "
            "Convert the error first: value.map_err(fn(e) -> ...)?",
        ),
        (
            "let f = fn(n: Int) do\n"
            "        if n > 1 then\n            return Err(E.mk(n))\n"
            "        end if\n        return Ok(parsed? + n)\n    end fn\n"
            "    return f(1)",
            "lambda returns Result[Int, {}] but '?' propagates {}",
        ),
    ],
)
def test_errors_of_two_modules_with_one_name_are_told_apart(
    body: str, message: str
) -> None:
    source = (
        "import Eu as E\nimport Us as U\nimport Eu (Item)\n"
        '@untested("t")\nfunc f(text: String) -> Result[Int, Item]\n'
        "    let parsed = parse_int(text).to_result(U.mk(1))\n"
        f"    {body}\nend func\n"
    )
    (error,) = geno.check(source, modules=_ITEM_MODULES).diagnostics
    names = "Item of module 'Eu'", "Item of module 'Us'"
    assert error.message == "Error type mismatch in '?': " + message.format(*names)


def test_a_type_of_this_file_is_told_apart_from_an_imported_one() -> None:
    source = (
        "import Us as U\ntype Item = Item(n: Int)\n"
        "func make() -> Item\n    example () -> Item(1)\n    return U.mk(1)\n"
        "end func\nfunc main() -> Unit\n    print(make())\nend func\n"
    )
    (error,) = geno.check(source, modules=_ITEM_MODULES).diagnostics
    assert error.message == (
        "Return type mismatch: expected Item of this file, got Item of module 'Us'"
    )
