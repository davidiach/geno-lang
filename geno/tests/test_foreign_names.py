"""Names that other languages have for an operation.

A name whose Geno operation does the same is renamed by a fix; for the others
the message says what to write.
"""

from __future__ import annotations

import pytest

import geno


def _main(body: str, result: str = "String") -> str:
    lines = "\n".join(f"    {line}" for line in body.split("\n"))
    return f"func main() -> {result}\n{lines}\nend func\n"


@pytest.mark.parametrize(
    ("expression", "rewritten", "value"),
    [
        ('"aB".to_lowercase()', '"aB".to_lower()', "ab"),
        ('"aB".to_uppercase()', '"aB".to_upper()', "AB"),
        ('"  a ".ltrim()', '"  a ".trim_start()', "a "),
        ('"  a ".rtrim()', '"  a ".trim_end()', "  a"),
        ('"  a ".trim_left()', '"  a ".trim_start()', "a "),
        ('"a".pad_start(3, "-")', '"a".pad_left(3, "-")', "--a"),
        ('"abab".rfind("b")', '"abab".last_index_of("b")', "Some(value: 3)"),
        ('"a1".is_alnum()', '"a1".is_alphanumeric()', "true"),
        ('" ".is_space()', '" ".is_whitespace()', "true"),
        ('"ab".is_alphabetic()', '"ab".is_alpha()', "true"),
        ('"1.5".to_float()', '"1.5".parse_float()', "Some(value: 1.5)"),
        ('"a\\nb".split_lines()', '"a\\nb".lines()', '["a", "b"]'),
        ('"ab".to_list()', '"ab".to_chars()', '["a", "b"]'),
        ('Some(1).ok_or("none")', 'Some(1).to_result("none")', "Ok(value: 1)"),
        ("Some(1).value_or(2)", "Some(1).unwrap_or(2)", "1"),
        ("[1, 1].uniq()", "[1, 1].unique()", "[1]"),
        ("[1, 2, 3].chunks(2)", "[1, 2, 3].chunk(2)", "[[1, 2], [3]]"),
        ("[1, 3, 2].maximum()", "[1, 3, 2].max()", "Some(value: 3)"),
        ('{"a": 1}.has_key("a")', '{"a": 1}.contains_key("a")', "true"),
        ('{"a": 1}.delete("a")', '{"a": 1}.remove("a")', "{}"),
        ('{"a": 1}.to_list()', '{"a": 1}.entries()', '[("a", 1)]'),
        ("ok(1).unwrap_or(2)", "Ok(1).unwrap_or(2)", "1"),
        ('", ".join(["a", "b"])', '["a", "b"].join(", ")', "a, b"),
        (
            '", ".join(str(x) for x in [1, 2] if x > 1)',
            '[to_string(x) for x in [1, 2] if x > 1].join(", ")',
            "2",
        ),
        (
            '"-".join(["a"] + ["b"])',
            '(["a"] + ["b"]).join("-")',
            "a-b",
        ),
        ('"-" * 5 + "|"', '"-".repeat(5) + "|"', "-----|"),
        ('3 * "ab"', '"ab".repeat(3)', "ababab"),
    ],
)
def test_a_name_for_the_same_operation_is_rewritten(
    expression: str, rewritten: str, value: str
) -> None:
    source = _main(f"return to_string({expression})")
    fixed = geno.fix(source)
    assert fixed.check.ok, [d.message for d in fixed.check.diagnostics]
    assert fixed.source == _main(f"return to_string({rewritten})")
    assert geno.run(fixed.source).value == value


def test_a_separator_in_a_variable_is_joined_from_the_list() -> None:
    source = _main('let sep = ", "\nlet parts = ["a", "b"]\nreturn sep.join(parts)')
    assert "return parts.join(sep)" in geno.fix(source).source


def test_a_removal_whose_result_is_lost_is_only_explained() -> None:
    """`m.delete(key)` changes the map elsewhere; `remove` returns another."""
    source = _main('let m = {"a": 1}\nm.delete("a")', "Unit")
    (diagnostic,) = geno.check(source).diagnostics
    assert "keep the result, as in x = x.remove(...)" in diagnostic.message
    assert diagnostic.fixes == ()


def test_a_removal_from_a_set_changes_it_in_both_languages() -> None:
    source = _main("let s = set_from_list([1, 2])\ns.delete(1)\nreturn s.size()", "Int")
    fixed = geno.fix(source)
    assert "    s.remove(1)\n" in fixed.source
    assert geno.run(fixed.source).value == 1


@pytest.mark.parametrize(
    ("expression", "hint"),
    [
        ('"abc".slice(0, 2)', "s[start:stop] is a piece of a String"),
        ('"abc".first()', "s[0] the first and s[-1] the last"),
        ("[1, 2].nth(0)", "xs[i] reads an element"),
        ("[1, 2].at(-1)", "xs[-1] the last"),
        ("[1, 2].prepend(0)", "[value] + xs"),
        ("[1, 2].take_last(1)", "xs[-2:] is the last two elements"),
        ("[1, 2].drop_last(1)", "xs[:-1]"),
        ("[1, 2].to_set()", "set_from_list(xs)"),
        ("[1, 2].to_vec()", "vec_from_list(xs)"),
        ("[1, 2].mean()", "Divide the sum by the length"),
        ("[1, 2].group(fn(x) -> x)", "xs.group_by(fn(x) -> key)"),
        ("[1, 2].rest()", "xs[1:] is the list without its first element"),
        ('{"a": 1}.update({"b": 2})', "a.merge(b) has the entries of both maps"),
        ('{"a": 1}.filter(fn(k, v) -> v > 0)', "m.filter_map(fn(key, value) -> ...)"),
        ("Some(1).map_or(0, fn(x) -> x)", "o.map(f).unwrap_or(default)"),
        ("4.minus(1)", "Write a - b"),
        ("sleep(1)", "sleep_ms(1000) for one second"),
        ("compare(1, 2)", "Compare with <, == and >"),
        ("rest([1, 2])", "xs[1:] is the list without its first element"),
        ("mean([1, 2])", "Divide the sum by the length"),
        ("minus(3, 1)", "Write a - b"),
        ("time()", "clock_now() is the time in seconds"),
        ("args()", "cli_args() returns the program's arguments"),
        ("exit(1)", "The program ends when main returns"),
        ("rand()", "random_int(low, high) and random_float()"),
        ("input()", "stdin_read_all() reads the whole input"),
    ],
)
def test_a_name_without_an_equal_says_what_to_write(expression: str, hint: str) -> None:
    source = _main(f"return to_string({expression})")
    diagnostic = geno.check(source).diagnostics[0]
    assert hint in diagnostic.message
    assert "Did you mean" not in diagnostic.message
    assert diagnostic.fixes == ()


def test_pass_is_the_empty_statement() -> None:
    source = _main(
        "if true then\n    pass\nend if\n"
        'match 1 with\n    | 1 -> pass\n    | _ -> print("other")\nend match',
        "Unit",
    )
    diagnostic = geno.check(source).diagnostics[0]
    assert "an empty block needs no statement" in diagnostic.message
    fixed = geno.fix(source)
    assert fixed.source == source.replace("pass", "()")
    assert fixed.check.ok


def test_a_lowercase_constructor_is_capitalized() -> None:
    source = "type Shape = Circle(r: Int) | Dot\n\n" + _main(
        "let shape = circle(3)\nlet o: Option[Int] = none\n"
        'return f"{shape} {some(1)} {o}"'
    )
    fixed = geno.fix(source)
    assert geno.run(fixed.source).value == "Circle(r: 3) Some(value: 1) None"
