"""Type errors made from other languages' habits name the Geno way out.

Each case is a program that a model or a person writes from habit. The
diagnostic keeps its usual first sentence and adds what to write instead;
where the rewrite is certain it carries a fix.
"""

from __future__ import annotations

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
