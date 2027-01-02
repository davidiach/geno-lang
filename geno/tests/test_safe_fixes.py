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


def test_a_variable_of_one_block_is_declared_there() -> None:
    source = _main("for i in range(3) do", "    twice = i * 2", "    print(twice)")
    source = source.replace("end func", "    end for\nend func")
    fixed = geno.fix(source)
    assert fixed.check.ok, fixed.source
    assert "        var twice = i * 2\n" in fixed.source
