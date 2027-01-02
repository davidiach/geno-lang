"""`geno check --fix` never changes what a program means.

A fix that renames applies only where the written name is a slip of the keys
for one known name, or another language's name for the same operation.
"""

from __future__ import annotations

import pytest

import geno


def _main(*lines: str) -> str:
    body = "".join(f"    {line}\n" for line in lines)
    return f"func main() -> Unit\n{body}end func\n"


def _messages(source: str) -> list[str]:
    return [d.message for d in geno.check(source).diagnostics]


@pytest.mark.parametrize(
    ("declared", "written"),
    [
        ("item", "items"),
        ("items", "item"),
        ("width1", "width2"),
        ("width", "width2"),
        ("n", "ns"),
        ("xs", "ys"),
        ("row_a", "row_b"),
        ("x_pos", "y_pos"),
        ("total_cost", "totals_cost"),
        ("sorted_xs", "unsorted_xs"),
        ("lower", "power"),
        ("start", "restart"),
        ("item11_2", "item1_12"),
    ],
)
def test_another_variable_name_is_hinted_and_not_renamed(
    declared: str, written: str
) -> None:
    source = _main(f"let {declared} = 1", f"print({written})")
    assert _messages(source)[0].startswith(f"Undefined variable: {written}")
    fixed = geno.fix(source)
    assert fixed.source == source
    assert not fixed.check.ok


@pytest.mark.parametrize(
    ("declared", "written"),
    [
        ("count", "cuont"),
        ("numbers", "nubmers"),
        ("total_cost", "total_csot"),
        ("row_count", "rowCount"),
        ("length2", "legnth2"),
        ("list1", "lis1t"),
        ("address", "addres"),
        ("middle", "midle"),
    ],
)
def test_a_slip_of_the_keys_is_renamed(declared: str, written: str) -> None:
    fixed = geno.fix(_main(f"let {declared} = 1", f"print({written})"))
    assert fixed.check.ok, fixed.source
    assert f"print({declared})" in fixed.source


def test_an_assignment_to_an_undeclared_name_declares_it() -> None:
    """`ns` used to become `n`, and the loop summed into the wrong variable."""
    source = _main(
        "let n = 10",
        "ns = 0",
        "for i in range(n) do",
        "    ns = ns + i",
        "end for",
        "print(ns)",
    )
    diagnostics = geno.check(source).diagnostics
    assert [d.message for d in diagnostics] == [
        "Undefined variable: ns. Declare it with 'var': var ns = 0"
    ]
    fixed = geno.fix(source)
    assert fixed.source == source.replace("    ns = 0", "    var ns = 0")
    config = geno.RunConfig(capabilities={"print"})
    assert geno.run(fixed.source, config=config).output == "45\n"


def test_an_undeclared_assignment_is_reported_once_per_function() -> None:
    body = (
        "total = 0",
        "total = total + 1",
        "total += 2",
        "if total > 1 then",
        "    total = 5",
        "end if",
        "print(total)",
    )
    source = _main(*body)
    helper = source.replace("func main()", "func other()", 1).replace(
        "    total = 0\n", "    example () -> ()\n    total = 0\n", 1
    )
    result = geno.check(source + helper)
    assert [d.location.line for d in result.diagnostics] == [2, 12]
    # The name has the value's type from there on.
    wrong = _main("total = 0", 'total = "a"')
    assert [d.location.line for d in geno.check(wrong).diagnostics] == [2, 3]


@pytest.mark.parametrize(
    ("lines", "advice"),
    [
        # `var` in the loop would start again each time round.
        (
            ("for i in range(3) do", "    total = total + i", "end for"),
            "Declare it with a first value before this, as in var total = 0",
        ),
        # Nor is the name known after the block.
        (
            ("if 1 < 2 then", "    total = 1", "end if", "print(total)"),
            "Declare it with 'var' before the block that assigns it, as in "
            "var total = 1",
        ),
        (
            ("while total < 3 do", "    total = total + 1", "end while"),
            "Declare it with a first value before this, as in var total = 0",
        ),
        # As likely a misspelled assignment as a new variable.
        (
            ("var totals = 1", "toatls = totals + 1", "print(totals)"),
            "Did you mean 'totals'? If it is a new variable: var toatls = totals + 1",
        ),
    ],
)
def test_no_fix_where_var_would_not_repair_the_assignment(
    lines: tuple[str, ...], advice: str
) -> None:
    source = _main(*lines)
    [message] = _messages(source)
    assert message.endswith(advice)
    assert geno.fix(source).source == source


def test_a_variable_named_as_a_function_is_declared_too() -> None:
    """`count` is a builtin: `count = 0` was told to copy the function."""
    source = _main(
        "count = 0",
        "for i in range(3) do",
        "    count = count + i",
        "end for",
        "print(count)",
    )
    assert _messages(source) == [
        "'count' is a function, not a variable. Declare it with 'var': var count = 0"
    ]
    fixed = geno.fix(source)
    assert fixed.source == source.replace("    count = 0", "    var count = 0")
    config = geno.RunConfig(capabilities={"print"})
    assert geno.run(fixed.source, config=config).output == "3\n"


def test_a_call_of_the_function_whose_name_is_assigned_still_works() -> None:
    source = _main("total = sum([1, 2])", "sum = 3", "print(sum)", "print(sum([1]))")
    assert [message.split(".")[0] for message in _messages(source)] == [
        "Undefined variable: total",
        "'sum' is a function, not a variable",
    ]
    source = _main("sum = sum([1, 2])", "print(sum)")
    assert _messages(source) == [
        "'sum' is a function, not a variable. Use another name for a variable, as "
        "in var new_sum = ..."
    ]


def test_a_variable_of_one_block_is_declared_there() -> None:
    source = _main("for i in range(3) do", "    twice = i * 2", "    print(twice)")
    source = source.replace("end func", "    end for\nend func")
    fixed = geno.fix(source)
    assert fixed.check.ok, fixed.source
    assert "        var twice = i * 2\n" in fixed.source


@pytest.mark.parametrize(
    "call",
    [
        # With `import Math`, whose sin, cos and log are near.
        *(
            f"{name}(0.5)"
            for name in (
                "sign",
                "log2",
                "log10",
                "asin",
                "acos",
                "atan",
                "cosh",
                "sinh",
            )
        ),
        "double(21)",
        "int_max()",
        "min_int()",
        "time()",
        "exit(1)",
        "rand()",
        "expect(1)",
        "sprintf(1)",
        "short(1)",
        "span(1)",
        '"a,b,c".rsplit_once(",")',
        '"a,b,c".rsplit(",")',
        '"a,b,c".rsplitn(2, ",")',
        '"a-b".partition("-")',
        "Ok(1).unwrap_err()",
        "Some(1).unwrap_or_else(fn() -> 2)",
        "[1, 2].foldr(0, fn(x: Int, acc: Int) -> x - acc)",
        "[1, 2].splice(0, 1)",
        "[1, 2].mean()",
        # An operation of that name keeps another result.
        "[1, 1, 2, 1].dedup()",
        '"AB1".isupper()',
        '"hello".substr(1, 3)',
        '"hello".substr(1)',
        '"a1b2".replaceAll("[0-9]", "")',
    ],
)
def test_another_operation_is_never_renamed(call: str) -> None:
    source = "import Math\n" + _main(f"print({call})")
    fixed = geno.fix(source)
    assert fixed.source == source
    assert not fixed.check.ok
    # The nearest name is not what was meant, so it is not suggested either.
    misleading = ("'sin'", "'cos'", "'log'", "'split'", "'exec'", "'sort'", "'head'")
    for message in _messages(source):
        assert not any(f"Did you mean {name}" in message for name in misleading)


def test_a_call_is_renamed_by_what_it_is_called_on() -> None:
    """`get` is `unwrap` for an Option, and a function of Map for a Map."""
    option = geno.fix(_main("print(get(Some(1)))"))
    assert "print(unwrap(Some(1)))" in option.source
    ages = _main('let ages = {"ann": 3}', 'print(get(ages, "ann"))')
    [message] = _messages(ages)
    assert message == "Undefined function: get. Did you forget to 'import Map'?"


def test_the_arguments_of_an_unknown_call_are_checked_too() -> None:
    for call in ("frobnicate", "Frobnicate"):
        messages = _messages(_main(f"print({call}(nope, [1].nah()))"))
        assert len(messages) == 3, messages


@pytest.mark.parametrize(
    ("call", "renamed"),
    [
        ('"a-b-c".replaceAll("-", "")', '"a-b-c".replace("-", "")'),
        ('"12".isdigit()', '"12".is_digit()'),
        ("Double(1)", "int_to_float(1)"),
    ],
)
def test_a_foreign_name_for_the_same_result_is_renamed(call: str, renamed: str) -> None:
    fixed = geno.fix(_main(f"print({call})"))
    assert fixed.check.ok, fixed.source
    assert f"print({renamed})" in fixed.source


def test_an_update_in_place_is_not_renamed_to_one_that_returns() -> None:
    """JavaScript's `m.set(k, v)` changes the map; `m.insert(k, v)` does not."""
    source = _main('var m = {"a": 1}', 'm.set("b", 2)', "print(m)")
    [message] = _messages(source)
    assert message.endswith(
        "Did you mean 'insert'? It returns a new value and changes nothing: keep "
        "the result, as in x = x.insert(...)"
    )
    assert geno.fix(source).source == source
    kept = source.replace('    m.set("b"', '    m = m.set("b"')
    assert geno.fix(kept).check.ok


def test_the_number_type_is_not_guessed() -> None:
    """`-> number` became `-> Float`, which printed 3.0 for a sum of Ints."""
    source = (
        "func total(xs: List[Int]) -> number\n    example [1, 2] -> 3\n"
        "    return xs.sum()\nend func\n"
    )
    assert "Int for whole numbers or Float for decimals" in _messages(source)[0]
    assert geno.fix(source).source == source


@pytest.mark.parametrize("name", ["size", "upper", "index", "items", "chars"])
def test_an_undefined_variable_does_not_become_a_function(name: str) -> None:
    source = _main(f"print({name})")
    assert geno.fix(source).source == source
