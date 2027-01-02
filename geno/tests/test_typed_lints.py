"""W304 and up: programs that check and then lose or change a value."""

from __future__ import annotations

import itertools
import random
import time
from pathlib import Path
from typing import Any

import pytest

import geno
from geno.__main__ import main as geno_main
from geno.ast_nodes import (
    ConstructorPattern,
    ListPattern,
    LiteralPattern,
    MatchArm,
    Pattern,
    RestPattern,
    TuplePattern,
    WildcardPattern,
)
from geno.diagnostics import Diagnostic, ErrorCode, Severity, apply_fix
from geno.tokens import SourceLocation
from geno.typechecker import TypeChecker
from geno.types import BoolType, IntType, ListType, OptionType, TupleType, Type

_NEW_CODES = frozenset({"W304", "W305", "W306", "W307", "W308", "W309", "W310"})


def _warnings(source: str) -> list[Diagnostic]:
    """The warnings of this module's lints; the program must check."""
    result = geno.check(source)
    assert result.ok, [str(d) for d in result.diagnostics]
    found = [d for d in result.diagnostics if d.code.value in _NEW_CODES]
    assert all(d.severity is Severity.WARNING for d in found)
    return found


def _one(source: str, code: ErrorCode) -> Diagnostic:
    (warning,) = _warnings(source)
    assert warning.code is code
    return warning


def _fixed(source: str, code: ErrorCode) -> str:
    """The source with the one warning's fix applied; it must settle it."""
    warning = _one(source, code)
    assert warning.fixes, warning.message
    fixed = apply_fix(source, warning.fixes[0])
    assert _warnings(fixed) == []
    return fixed


def _main(body: str, effects: str = "io") -> str:
    lines = "".join(f"    {line}\n" for line in body.split("\n"))
    return f"func main() -> Unit with {effects}\n{lines}end func\n"


# --- W304: a value that is not used ------------------------------------------


@pytest.mark.parametrize(
    ("declaration", "line", "fixed"),
    [
        ("var xs = [1]", "xs.append(4)", "xs = xs.append(4)"),
        ("var xs = [1]", "xs.sort()", "xs = xs.sort()"),
        ("var xs = [1]", "append(xs, 4)", "xs = append(xs, 4)"),
        ("var xs = [1]", "xs.sort().append(2)", "xs = xs.sort().append(2)"),
        ("var xs = [1]", "xs |> append(4)", "xs = xs |> append(4)"),
        ("var m = {1: 2}", "m.insert(3, 4)", "m = m.insert(3, 4)"),
        ('var s = "abc"', 's.replace("a", "c")', 's = s.replace("a", "c")'),
        ("var p = P(1, [])", "p with (x: 2)", "p = p with (x: 2)"),
        ("var p = P(1, [])", "p.xs.append(2)", "p.xs = p.xs.append(2)"),
        ("var p = P(1, [])", "moved(p)", "p = moved(p)"),
        ("var n = 1", "n == 2", "n = 2"),
        ("var p = P(1, [])", "p.x == 2", "p.x = 2"),
    ],
)
def test_a_lost_update_of_a_var_is_assigned(
    declaration: str, line: str, fixed: str
) -> None:
    source = (
        "type P = P(x: Int, xs: List[Int])\n\n"
        "func moved(p: P) -> P\n"
        "    example P(1, []) -> P(2, [])\n"
        "    return p with (x: p.x + 1)\n"
        "end func\n\n"
        + _main(
            f'{declaration}\nfor i in range(2) do\n    {line}\nend for\nprint("done")'
        )
    )
    warning = _one(source, ErrorCode.WARN_UNUSED_VALUE)
    assert fixed.partition(" = ")[0] + " = " in warning.message
    assert f"        {fixed}\n" in _fixed(source, ErrorCode.WARN_UNUSED_VALUE)


def test_a_lost_update_in_a_callback_offers_no_assignment() -> None:
    # `map` refuses a lambda that assigns to a captured variable.
    source = _main(
        "var out: List[Int] = []\n"
        "let units = [1, 2].map(fn(x) do out.append(x) end fn)\n"
        "print(units.length() + out.length())"
    )
    warning = _one(source, ErrorCode.WARN_UNUSED_VALUE)
    assert warning.message.endswith(
        "Write out = out.append(...), or use a for loop where the lambda may not "
        "change 'out'"
    )
    assert warning.fixes == ()


def test_a_lost_update_of_a_lambda_local_is_assigned() -> None:
    source = _main(
        "let sizes = [1, 2].map(fn(x) do\n"
        "    var own: List[Int] = []\n"
        "    own.append(x)\n"
        "    return own.length()\n"
        "end fn)\n"
        "print(sizes)"
    )
    assert "own = own.append(x)" in _fixed(source, ErrorCode.WARN_UNUSED_VALUE)


def test_a_lost_update_of_a_let_is_explained() -> None:
    source = _main("let xs = [2, 1]\nxs.sort()\nprint(xs)")
    warning = _one(source, ErrorCode.WARN_UNUSED_VALUE)
    assert warning.location is not None
    assert (warning.location.line, warning.location.column) == (3, 5)
    assert warning.message == (
        "'sort' returns a new List[Int] and leaves 'xs' as it was; the new one is "
        "not used. Name it, as in let changed = xs.sort(), or declare 'xs' with "
        "var and assign to it"
    )
    assert warning.fixes == ()


def test_a_lost_update_of_a_parameter_does_not_offer_var() -> None:
    source = (
        "func f(xs: List[Int]) -> Int\n"
        "    example [2, 1] -> 2\n"
        "    xs.sort()\n"
        "    return xs[0]\n"
        "end func\n"
    )
    message = _one(source, ErrorCode.WARN_UNUSED_VALUE).message
    assert message.endswith("Name it, as in let changed = xs.sort()")


@pytest.mark.parametrize(
    "line",
    [
        "xs.length()",
        "xs.length() + 1",
        "xs == [1]",
        "xs[0]",
        "[1, 2]",
        'f"{xs}"',
        "max(1, 2)",
        "not xs.is_empty()",
    ],
)
def test_a_value_without_an_effect_says_how_to_drop_it(line: str) -> None:
    source = _main(f"let xs = [1]\nif true then\n    print(xs)\nend if\n{line}")
    warning = _one(source, ErrorCode.WARN_UNUSED_VALUE)
    assert warning.message.endswith(
        "To drop it on purpose, write let _ignored = ..."
    ), warning.message
    named = source.replace(f"    {line}\n", f"    let _ignored = {line}\n")
    assert _warnings(named) == []


def test_a_value_that_looks_like_the_result_offers_return() -> None:
    source = (
        "func check_age(age: Int) -> Result[Int, String]\n"
        "    example 3 -> Ok(3)\n"
        "    if age < 0 then\n"
        '        Err("negative")\n'
        "    end if\n"
        "    return Ok(age)\n"
        "end func\n"
    )
    assert '        return Err("negative")\n' in _fixed(
        source, ErrorCode.WARN_UNUSED_VALUE
    )


def test_a_block_lambda_that_loses_its_value_offers_return() -> None:
    source = _main("print([1, 2].map(fn(x) do x + 1 end fn))")
    assert "fn(x) do return x + 1 end fn" in _fixed(source, ErrorCode.WARN_UNUSED_VALUE)


def test_a_lambda_in_a_list_has_the_result_its_annotation_says() -> None:
    lambdas = "[fn(n) do n + 1 end fn]"
    unit = _main(f"let fs: List[(Int) -> Unit] = {lambdas}\nprint(fs.length())")
    assert not _one(unit, ErrorCode.WARN_UNUSED_VALUE).fixes
    unknown = _main(f"print({lambdas.replace('fn(n)', 'fn(n: Int)')}.length())")
    assert "do return n + 1 end fn" in _fixed(unknown, ErrorCode.WARN_UNUSED_VALUE)


def test_a_comparison_in_a_test_offers_assert() -> None:
    source = (
        "func f(x: Int) -> Int\n    return x + 1\nend func\n\n"
        'test "adds one"\n    f(1) == 2\nend test\n'
    )
    assert "    assert f(1) == 2\n" in _fixed(source, ErrorCode.WARN_UNUSED_VALUE)


def test_a_function_named_without_a_call_offers_the_call() -> None:
    source = (
        'func greet() -> Unit with io\n    example () -> ()\n    print("hi")\n'
        "end func\n\n" + _main("greet")
    )
    assert "    greet()\n" in _fixed(source, ErrorCode.WARN_UNUSED_VALUE)


@pytest.mark.parametrize(
    "line",
    [
        'print("x")',
        "v.push(1)",
        "v.vec_pop()",
        "pop_all(v)",
        "Some(1).unwrap()",
        "xs.length() > 0 and pop_all(v) > 0",
        "if xs.is_empty() then print(1) else print(2) end if",
        '"a note"',
        "match xs with | [] -> () | _ -> print(xs) end match",
    ],
)
def test_a_line_with_an_effect_does_not_warn(line: str) -> None:
    source = (
        "func pop_all(v: Vec[Int]) -> Int with mutation\n"
        "    example vec_from_list([1]) -> 1\n"
        "    let size = v.length()\n"
        "    while v.length() > 0 do\n"
        "        v.vec_pop()\n"
        "    end while\n"
        "    return size\n"
        "end func\n\n"
        + _main(
            f"let xs = [1]\nlet v = vec_from_list(xs)\n{line}\nprint(xs)",
            "io, mutation",
        )
    )
    assert _warnings(source) == []


def test_a_lost_value_warns_once_in_an_or_pattern_arm() -> None:
    source = (
        "type T = A(n: Int) | B(n: Int)\n\n"
        "func f(t: T) -> Int\n"
        "    example A(1) -> 1\n"
        "    match t with\n"
        "        | A(n) | B(n) ->\n"
        "            n + 1\n"
        "            return n\n"
        "    end match\n"
        "end func\n"
    )
    _one(source, ErrorCode.WARN_UNUSED_VALUE)


# --- W305: a Result nobody looks at -------------------------------------------

_SAVE = (
    "func save(x: Int) -> Result[Int, String] with io\n"
    "    example 1 -> Ok(1)\n"
    "    print(x)\n"
    "    return Ok(x)\n"
    "end func\n\n"
)


@pytest.mark.parametrize(
    ("line", "fixed"),
    [
        ("save(1)", "save(1)?"),
        ("save(\n        1\n    )", "save(\n        1\n    )?"),
        ("save(1).map(fn(n) -> n + 1)", "save(1).map(fn(n) -> n + 1)?"),
        ('save("(".length())', 'save("(".length())?'),
        ("save(1)\n        .map(fn(n) -> 2)", "save(1)\n        .map(fn(n) -> 2)?"),
    ],
)
def test_a_dropped_result_offers_the_question_mark(line: str, fixed: str) -> None:
    source = (
        _SAVE + "func both() -> Result[String, String] with io\n"
        '    example () -> Ok("done")\n'
        f'    {line}\n    return Ok("done")\nend func\n'
    )
    warning = _one(source, ErrorCode.WARN_UNUSED_RESULT)
    assert "an error in it goes unnoticed. Write ? after the call" in warning.message
    assert f"    {fixed}\n    return" in _fixed(source, ErrorCode.WARN_UNUSED_RESULT)


def test_a_dropped_result_where_no_error_can_go_is_explained() -> None:
    source = _SAVE + _main("save(1)")
    warning = _one(source, ErrorCode.WARN_UNUSED_RESULT)
    assert "Handle it with match, or stop on an error with .unwrap()" in warning.message
    assert warning.fixes == ()


@pytest.mark.parametrize(
    "line",
    [
        "save(1).unwrap()",
        "let _ignored = save(1)",
        'match save(1) with | Ok(_) -> () | Err(e) -> print("no") end match',
        'if save(1).is_err() then\n        print("no")\n    end if',
    ],
)
def test_a_result_that_is_handled_does_not_warn(line: str) -> None:
    assert _warnings(_SAVE + _main(line)) == []


def test_an_option_of_a_call_with_an_effect_does_not_warn() -> None:
    source = _main("let v = vec_from_list([1, 2])\nv.vec_pop()\nprint(v.length())")
    assert _warnings(source) == []


# --- W306: an async call that nothing awaits -----------------------------------

_LOAD = '@untested("async")\nasync func load(x: Int) -> Int\n    return x\nend func\n\n'


@pytest.mark.parametrize(
    ("line", "fixed"),
    [("load(3)", "await load(3)"), ("let n = load(3)", "let n = await load(3)")],
)
def test_an_async_call_that_is_dropped_offers_await(line: str, fixed: str) -> None:
    source = _LOAD + "async " + _main(f'{line}\nprint("done")')
    warning = _one(source, ErrorCode.WARN_NOT_AWAITED)
    assert "it may never run" in warning.message
    assert f"    {fixed}\n" in _fixed(source, ErrorCode.WARN_NOT_AWAITED)


def test_an_async_call_in_a_plain_function_says_who_can_await() -> None:
    source = (
        _LOAD + "func start() -> Unit\n    example () -> ()\n    load(1)\nend func\n"
    )
    warning = _one(source, ErrorCode.WARN_NOT_AWAITED)
    assert "Only an async function and main can await" in warning.message
    assert warning.fixes == ()


@pytest.mark.parametrize(
    "body",
    [
        "let n = load(3)\nprint(await n)",
        "let _n = load(3)",
        "let calls = [1].map(load)\nfor call in calls do\n    print(await call)\nend for",
        "print(await load(1))",
    ],
)
def test_an_async_call_that_is_read_does_not_warn(body: str) -> None:
    assert _warnings(_LOAD + "async " + _main(body)) == []


def test_an_async_call_is_lost_when_only_another_variable_of_its_name_is_read() -> None:
    source = _LOAD + _main(
        'if "a" == "b" then\n    let call = load(1)\nend if\nlet call = 3\nprint(call)'
    )
    warning = _one(source, ErrorCode.WARN_NOT_AWAITED)
    assert warning.message.startswith("Nothing reads 'call'")


@pytest.mark.parametrize("line", ["range(3).map(load)", "let calls = [1].map(load)"])
def test_a_list_of_async_calls_that_is_dropped_warns(line: str) -> None:
    warning = _one(_LOAD + _main(line), ErrorCode.WARN_NOT_AWAITED)
    assert warning.fixes == ()


# --- W307: an Int division used as a Float -------------------------------------


@pytest.mark.parametrize(
    ("line", "fixed"),
    [
        ("let a: Float = n / 2", "let a: Float = n.to_float() / 2"),
        ("let a: Float = 1 / 3", "let a: Float = 1.0 / 3"),
        ("let a: Float = n / 2 * 100", "let a: Float = n.to_float() / 2 * 100"),
        ("let a: Float = n / 2 / 2", "let a: Float = n.to_float() / 2 / 2"),
        ("let a: Float = -(n / 2)", "let a: Float = -(n.to_float() / 2)"),
        ("let a: Float = (n + 1) / 2", "let a: Float = (n + 1).to_float() / 2"),
        ("let a: Float = n * 3 / 2", "let a: Float = int_to_float(n * 3) / 2"),
        ("let a: Float = -3 / 2", "let a: Float = int_to_float(-3) / 2"),
        (
            "let a: Float = xs.sum() / xs.length()",
            "let a: Float = xs.sum().to_float() / xs.length()",
        ),
        (
            "let a: Float = if n > 1 then n / 2 else 0.5 end if",
            "let a: Float = if n > 1 then n.to_float() / 2 else 0.5 end if",
        ),
        ("let a = 1.5 * (n / 2)", "let a = 1.5 * (n.to_float() / 2)"),
        ("let a = n / 2 > 0.5", "let a = n.to_float() / 2 > 0.5"),
        ("let a = [n / 2, 0.5]", "let a = [n.to_float() / 2, 0.5]"),
        ("let a = floor(n / 2 * 1.5)", "let a = floor(n.to_float() / 2 * 1.5)"),
        ("let a = sqrt(n / 2)", "let a = sqrt(n.to_float() / 2)"),
        ("let a = max(n / 2, 0.5)", "let a = max(n.to_float() / 2, 0.5)"),
        ("let a = (n / 2) |> sqrt", "let a = (n.to_float() / 2) |> sqrt"),
        ("let a = int_to_float(n / 2)", "let a = n.to_float() / 2"),
        ("let a = (n / 2).to_float()", "let a = n.to_float() / 2"),
        ("let a = 2.0 ** int_to_float(n / 2)", "let a = 2.0 ** (n.to_float() / 2)"),
        (
            "let a: Vec[Float] = [n / 2] |> vec_from_list",
            "let a: Vec[Float] = [n.to_float() / 2] |> vec_from_list",
        ),
        (
            "let a: Array[Float] = array_new(2, n / 2)",
            "let a: Array[Float] = array_new(2, n.to_float() / 2)",
        ),
        (
            "let a = [(n / 2, 0.5), (1.5, 2)]",
            "let a = [(n.to_float() / 2, 0.5), (1.5, 2)]",
        ),
        ('let a = f"{n / 2:.1f}%"', 'let a = f"{n.to_float() / 2:.1f}%"'),
        ('let a = f"{2 / 3 * 100:.1f}%"', 'let a = f"{2.0 / 3 * 100:.1f}%"'),
    ],
)
def test_an_int_division_used_as_a_float_warns(line: str, fixed: str) -> None:
    source = _main(f"let xs = [1, 2]\nlet n = xs.length()\n{line}\nprint(a)\nprint(n)")
    warning = _one(source, ErrorCode.WARN_INT_DIVISION)
    assert warning.message.startswith("'/' between two Ints drops the fraction")
    assert f"    {fixed}\n" in _fixed(source, ErrorCode.WARN_INT_DIVISION)


def test_the_fixed_average_keeps_its_fraction() -> None:
    source = (
        "func average(xs: List[Int]) -> Float\n"
        "    example [1, 2] -> 1.5\n"
        "    return xs.sum() / xs.length()\n"
        "end func\n\n" + _main("print(average([1, 2]))")
    )
    fixed = _fixed(source, ErrorCode.WARN_INT_DIVISION)
    result = geno.run(fixed, config=geno.RunConfig(capabilities=["print"]))
    assert (result.ok, result.output) == (True, "1.5\n")


def test_a_contract_that_divides_ints_warns() -> None:
    source = (
        "func half(n: Int) -> Float\n"
        "    requires n > 0\n"
        "    ensures result == n / 2\n"
        "    example 2 -> 1.0\n"
        "    return n.to_float() / 2.0\n"
        "end func\n"
    )
    _one(source, ErrorCode.WARN_INT_DIVISION)


@pytest.mark.parametrize(
    "line",
    [
        "let a = n / 2",
        "let whole = n / 2\n    let a: Float = whole",
        "let a: Float = n / 10 * 10",
        "let a: Float = n / 10 % 10",
        "let a: Float = xs[n / 2]",
        "let a: Float = 6 / 3",
        "let a: Float = n.to_float() / 2",
        "let a = 1.5 * n / 2",
        "let a = floor(n / 2)",
        "let a = (n / 2).floor()",
        "let a = (n / 2) |> floor",
        'let a = f"{n / 2:4d}"',
        'let a = f"{n / 2}"',
    ],
)
def test_an_int_division_on_purpose_does_not_warn(line: str) -> None:
    source = _main(
        f"let xs = [1, 2, 3]\nlet n = xs.length()\n{line}\nprint(a)\nprint(n)"
    )
    assert _warnings(source) == []


def test_a_call_into_a_module_is_known_by_its_name() -> None:
    source = "import Math\n\n" + _main(
        "let n = 3\nprint(Math.floor(n / 2))\nMath.sqrt(2.0)"
    )
    (warning,) = _warnings(source)
    assert warning.code == ErrorCode.WARN_UNUSED_VALUE
    assert warning.message.startswith("'Math.sqrt' only returns a value")


def test_a_piped_conversion_is_explained_without_a_fix() -> None:
    source = _main("let n = 3\nprint((n / 2) |> int_to_float)")
    assert _one(source, ErrorCode.WARN_INT_DIVISION).fixes == ()


# --- W308: a match arm that never runs -----------------------------------------


def _match(arms: str, scrutinee: str = "Option[Int]", example: str = "None") -> str:
    lines = "".join(f"        {line}\n" for line in arms.split("\n"))
    return (
        "type Color = Red | Green | Blue\n"
        "type Shape = Circle(r: Int) | Dot\n"
        "let limit = 10\n\n"
        f"func f(x: {scrutinee}) -> Int\n"
        f"    example {example} -> 1\n"
        f"    match x with\n{lines}    end match\n"
        "end func\n"
    )


def test_a_constructor_in_lower_case_offers_the_constructors() -> None:
    source = _match(
        "| red -> return 1\n| green -> return 2\n| blue -> return 3", "Color", "Blue"
    )
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.message == (
        "'red' is a new variable here and takes any value, so the arm at line 9 never "
        "runs. To match the constructor, write Red"
    )
    assert warning.location is not None
    assert (warning.location.line, warning.location.column) == (8, 11)
    fixed = _fixed(source, ErrorCode.WARN_UNREACHABLE_ARM)
    for constructor in ("| Red ->", "| Green ->", "| Blue ->"):
        assert constructor in fixed


def test_a_constructor_with_fields_in_lower_case_is_explained() -> None:
    source = _match("| circle -> return 1\n| Dot -> return 2", "Shape", "Dot")
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.message.endswith("To match the constructor, write Circle(...)")
    assert warning.fixes == ()


@pytest.mark.parametrize(
    "arms",
    [
        "| red -> return rank(red)\n| green -> return 2\n| blue -> return 3",
        "| red -> return 1\n| green -> return rank(green)\n| blue -> return 3",
        "| red -> return 1\n| green when green == x -> return 2\n| blue -> return 3",
    ],
)
def test_a_constructor_in_lower_case_that_an_arm_reads_has_no_fix(arms: str) -> None:
    # `Red` binds nothing, so the arm's `red` would be undefined.
    rank = (
        "func rank(c: Color) -> Int\n    example Red -> 1\n    return 1\nend func\n\n"
    )
    warning = _one(rank + _match(arms, "Color", "Blue"), ErrorCode.WARN_UNREACHABLE_ARM)
    assert "To match the constructor, write Red. Its arm uses" in warning.message
    assert warning.fixes == ()


def test_a_constructor_in_lower_case_that_another_block_names_has_a_fix() -> None:
    source = _match(
        "| red -> return 1\n| green -> return 2\n| blue -> return 3", "Color", "Blue"
    )
    source += (
        "\nfunc g(red: Int) -> Int\n    example 1 -> 1\n    return red\nend func\n"
    )
    assert "| Red -> return 1" in _fixed(source, ErrorCode.WARN_UNREACHABLE_ARM)


def test_a_variable_of_another_type_named_in_a_pattern_offers_no_comparison() -> None:
    source = _main(
        'let limit = "x"\nmatch 3 with\n    | limit -> print(limit)\n'
        "    | _ -> print(0)\nend match\nprint(limit)"
    )
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.message.startswith("This arm never runs")


def test_a_comparison_takes_a_name_that_the_match_does_not_assign_to() -> None:
    source = _main(
        "let limit = 3\nvar value = 0\nmatch 3 with\n    | limit -> value = 1\n"
        "    | _ -> value = 2\nend match\nprint(value + limit)"
    )
    fixed = _fixed(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert "| other when other == limit -> value = 1" in fixed


def test_a_constant_named_in_a_pattern_offers_a_comparison() -> None:
    source = _match("| limit -> return 1\n| _ -> return 2", "Int", "10")
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert "To compare with the 'limit' defined before the match" in warning.message
    fixed = _fixed(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert "| value when value == limit -> return 1" in fixed
    result = geno.run(
        fixed + _main("print(f(10))\nprint(f(3))"),
        config=geno.RunConfig(capabilities=["print"]),
    )
    assert (result.ok, result.output) == (True, "1\n2\n")


@pytest.mark.parametrize(
    ("arms", "line", "reason"),
    [
        (
            "| _ -> return 1\n| Some(n) -> return n\n| None -> return 2",
            9,
            "the arm at line 8 takes every value",
        ),
        (
            "| other -> return 1\n| _ -> return 2",
            9,
            "the arm at line 8 takes every value",
        ),
        (
            "| Some(n) -> return n\n| Some(3) -> return 2\n| None -> return 1",
            9,
            "the arm at line 8 takes every value it matches",
        ),
        (
            "| Some(1) | Some(2) -> return 1\n| Some(2) | Some(1) -> return 2\n"
            "| _ -> return 1",
            9,
            "the arm at line 8 takes every value it matches",
        ),
    ],
)
def test_an_arm_after_one_that_takes_its_values_warns(
    arms: str, line: int, reason: str
) -> None:
    warning = _one(_match(arms), ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.location is not None and warning.location.line == line
    assert warning.message.partition(": ")[2] == reason


def test_an_arm_that_several_arms_cover_warns() -> None:
    source = _match(
        "| Some(true) -> return 1\n| Some(false) -> return 2\n"
        "| Some(b) -> return 3\n| None -> return 1",
        "Option[Bool]",
    )
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.message == (
        "This arm never runs: the arms before it take every value it matches"
    )


def test_one_alternative_that_never_runs_is_named() -> None:
    source = _match("| Some(1) | Some(2) | Some(1) -> return 1\n| _ -> return 1")
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.message.startswith("This alternative never runs")
    assert warning.location is not None and warning.location.column == 31


@pytest.mark.parametrize(
    "arms",
    [
        "| Some(n) -> return n\n| None -> return 1\n| _ -> return 2",
        "| Some(n) when n > 3 -> return n\n| Some(n) -> return 1\n| None -> return 1",
        "| Some(3) -> return 1\n| Some(n) -> return n\n| None -> return 1",
        "| n when n.is_some() -> return 2\n| _ -> return 1",
    ],
)
def test_arms_that_run_or_a_safe_default_do_not_warn(arms: str) -> None:
    assert _warnings(_match(arms)) == []


def test_an_if_let_that_is_always_true_warns() -> None:
    source = _main(
        "let found = [1].find(fn(x) -> x > 3)\n"
        "if let n = found then\n    print(found)\nend if"
    )
    warning = _one(source, ErrorCode.WARN_UNREACHABLE_ARM)
    assert warning.message.endswith("To take the value out, write Some(n)")
    for pattern in ("Some(n)", "Some(3) | Some(4)"):
        assert _warnings(source.replace("let n =", f"let {pattern} =", 1)) == []


_NO_LOCATION = SourceLocation(1, 1, "<test>")


def _random_pattern(rng: random.Random, kind: str, depth: int = 0) -> Pattern:
    if depth > 3 or rng.random() < 0.3:
        return WildcardPattern(_NO_LOCATION)
    if kind == "bool":
        return LiteralPattern(_NO_LOCATION, rng.random() < 0.5)
    if kind == "int":
        return LiteralPattern(_NO_LOCATION, rng.randrange(2))
    if kind == "option":
        if rng.random() < 0.4:
            return ConstructorPattern(_NO_LOCATION, "None", [])
        inner = _random_pattern(rng, "bool", depth + 1)
        return ConstructorPattern(_NO_LOCATION, "Some", [inner])
    if kind == "pair":
        parts = [_random_pattern(rng, part, depth + 1) for part in ("bool", "option")]
        return TuplePattern(_NO_LOCATION, parts)
    items = [_random_pattern(rng, "int", depth + 1) for _ in range(rng.randrange(3))]
    if rng.random() < 0.5:
        items.insert(rng.randrange(len(items) + 1), RestPattern(_NO_LOCATION))
    return ListPattern(_NO_LOCATION, items)


def _matches(pattern: Pattern, value: Any) -> bool:
    if isinstance(pattern, WildcardPattern):
        return True
    if isinstance(pattern, LiteralPattern):
        return type(pattern.value) is type(value) and pattern.value == value
    if isinstance(pattern, ConstructorPattern):
        if pattern.constructor == "None":
            return value is None
        return value is not None and _matches(pattern.subpatterns[0], value[0])
    if isinstance(pattern, TuplePattern):
        return all(map(_matches, pattern.elements, value))
    assert isinstance(pattern, ListPattern)
    rest = [i for i, e in enumerate(pattern.elements) if isinstance(e, RestPattern)]
    if not rest:
        return len(value) == len(pattern.elements) and all(
            map(_matches, pattern.elements, value)
        )
    head, tail = pattern.elements[: rest[0]], pattern.elements[rest[0] + 1 :]
    return (
        len(value) >= len(head) + len(tail)
        and all(map(_matches, head, value))
        and all(map(_matches, tail, value[len(value) - len(tail) :]))
    )


_OPTIONS: list[Any] = [None, [True], [False]]
_VALUES: dict[str, tuple[Type, list[Any]]] = {
    "bool": (BoolType(), [True, False]),
    "int": (IntType(), [0, 1, 2]),
    "option": (OptionType(BoolType()), _OPTIONS),
    "pair": (
        TupleType((BoolType(), OptionType(BoolType()))),
        list(itertools.product([True, False], _OPTIONS)),
    ),
    "list": (
        ListType(IntType()),
        [list(v) for n in range(6) for v in itertools.product([0, 1, 2], repeat=n)],
    ),
}


@pytest.mark.parametrize("kind", list(_VALUES))
def test_unreachable_arms_agree_with_trying_every_value(kind: str) -> None:
    rng = random.Random(f"arms of {kind}")
    type_, values = _VALUES[kind]
    checker = TypeChecker()
    for _ in range(150):
        arms = [
            MatchArm(_random_pattern(rng, kind), [], _NO_LOCATION) for _ in range(5)
        ]
        found = {index for index, _by in checker._find_unreachable_arms(type_, arms)}
        left = list(values)
        for index, arm in enumerate(arms):
            reached = [value for value in left if _matches(arm.pattern, value)]
            left = [value for value in left if not _matches(arm.pattern, value)]
            default = isinstance(arm.pattern, WildcardPattern) and not any(
                isinstance(other.pattern, WildcardPattern) for other in arms[:index]
            )
            assert (index in found) == (not reached and not default), arms


def test_a_large_match_is_checked_quickly() -> None:
    arms = [
        MatchArm(
            TuplePattern(
                _NO_LOCATION,
                [LiteralPattern(_NO_LOCATION, n), LiteralPattern(_NO_LOCATION, n % 7)],
            ),
            [],
            _NO_LOCATION,
        )
        for n in range(300)
    ]
    checker = TypeChecker()
    start = time.perf_counter()
    assert not list(
        checker._find_unreachable_arms(TupleType((IntType(), IntType())), arms)
    )
    assert time.perf_counter() - start < 5


# --- W309: a regular expression the runtime refuses ---------------------------


@pytest.mark.parametrize(
    "pattern",
    ["\\\\d+", "[0-9]+-[0-9]+", "x$", "(", "[a-z]+=[0-9]+", "(a+)+", "a" * 1001],
)
def test_a_refused_pattern_is_reported_in_the_words_of_the_runtime(
    pattern: str,
) -> None:
    source = _main(f'print(regex_find_all("{pattern}", "abc"))', "io, regex")
    warning = _one(source, ErrorCode.WARN_REFUSED_PATTERN)
    result = geno.run(
        source, config=geno.RunConfig(capabilities=["print", "regex"], timeout=10)
    )
    assert not result.ok
    (failure,) = [d for d in result.diagnostics if d.severity is Severity.ERROR]
    reason = warning.message.partition("when it is used: ")[2]
    assert reason.startswith("regex_find_all: ")
    assert failure.message == reason


@pytest.mark.parametrize(
    "body",
    [
        'print(regex_replace(text: "a", pattern: "(", replacement: "b"))',
        'let pattern = "("\nprint(regex_match(pattern, "a"))',
        'print(["a"].map(fn(s) -> s).length())\nprint(regex_match(PATTERN, "a"))',
    ],
)
def test_a_refused_pattern_is_found_by_name(body: str) -> None:
    source = 'let constant = "("\n\n' + _main(body, "io, regex")
    _one(source.replace("PATTERN", "constant"), ErrorCode.WARN_REFUSED_PATTERN)


@pytest.mark.parametrize(
    "body",
    [
        'print(regex_match("[0-9]+", "a1"))',
        'var pattern = "("\npattern = "a"\nprint(regex_match(pattern, "a"))',
        'print(["(", "a"].filter(fn(pattern) -> pattern != "("))',
        'let pattern = "("\nif true then\n    let pattern = "a"\n'
        '    print(regex_match(pattern, "a"))\nend if',
    ],
)
def test_a_pattern_that_may_work_does_not_warn(body: str) -> None:
    assert _warnings(_main(body, "io, regex")) == []


@pytest.mark.parametrize(
    ("constant", "other", "warns"), [("a", "(", False), ("(", "a", True)]
)
def test_a_pattern_is_looked_up_where_it_is_used(
    constant: str, other: str, warns: bool
) -> None:
    # The `let` of the other block is not what the call reads.
    source = f'let pattern = "{constant}"\n\n' + _main(
        f'if "a" == "b" then\n    let pattern = "{other}"\n    print(pattern)\n'
        'end if\nprint(regex_match(pattern, "a"))',
        "io, regex",
    )
    found = [(w.code, w.location.line) for w in _warnings(source) if w.location]
    assert found == ([(ErrorCode.WARN_REFUSED_PATTERN, 1)] if warns else [])


# --- W310: a typed hole --------------------------------------------------------


def test_an_unfilled_hole_warns() -> None:
    source = _main("let total: Int = ?count: Int\nprint(total)")
    warning = _one(source, ErrorCode.WARN_UNFILLED_HOLE)
    assert warning.location is not None
    assert (warning.location.line, warning.location.column) == (2, 22)
    assert warning.message == (
        "The typed hole '?count' is not filled in: the program stops when it gets "
        "here. Write a value of type Int in its place"
    )


# --- Every surface -----------------------------------------------------------

_LOSES_AN_ITEM = _main("var xs: List[Int] = []\nxs.append(1)\nprint(xs)")


def test_geno_check_prints_the_warnings_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "Main.geno"
    path.write_text(_LOSES_AN_ITEM)
    try:
        geno_main(["check", str(path)])
    except SystemExit as exc:
        assert exc.code in (0, None)
    out = capsys.readouterr()
    assert "Write xs = xs.append(1) [W304]" in out.err
    assert "1 warning\n" in out.out


def test_check_path_reports_each_module_of_a_project(tmp_path: Path) -> None:
    (tmp_path / "Helper.geno").write_text(
        "func f(xs: List[Int]) -> Int\n    example [1] -> 1\n    xs.sort()\n"
        "    return xs[0]\nend func\n"
    )
    (tmp_path / "Main.geno").write_text(
        "import Helper (f)\n\n" + _LOSES_AN_ITEM.replace("print(xs)", "print(f(xs))")
    )
    result = geno.check_path(str(tmp_path / "Main.geno"))
    assert result.ok
    assert sorted(
        (Path(d.location.filename).name, d.location.line)
        for d in result.diagnostics
        if d.location is not None and d.code is ErrorCode.WARN_UNUSED_VALUE
    ) == [("Helper.geno", 3), ("Main.geno", 5)]


def test_mcp_check_returns_the_fix(tmp_path: Path) -> None:
    from geno.mcp_server import GenoMcpServer, McpServerConfig

    server = GenoMcpServer(McpServerConfig(root=tmp_path))
    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "geno_check", "arguments": {"source": _LOSES_AN_ITEM}},
        }
    )
    assert response is not None
    content = response["result"]["structuredContent"]
    assert content["ok"] is True
    (warning,) = content["diagnostics"]
    assert (warning["code"], warning["severity"]) == ("W304", "warning")
    assert warning["fixes"][0]["edits"][0]["text"] == "xs = "


def test_the_editor_shows_the_warning_and_its_fix(tmp_path: Path) -> None:
    pytest.importorskip("pygls")
    from geno.lsp_server import _project_diagnostics
    from geno.project_resolution import resolve_project_context

    path = tmp_path / "Main.geno"
    path.write_text(_LOSES_AN_ITEM)
    resolved = resolve_project_context(str(path))
    found = _project_diagnostics(
        resolved.project, resolved.dependency_graph, path.as_uri()
    )
    (shown,) = found[path.as_uri()]
    assert (shown.code, shown.range.start.line) == ("W304", 2)
    assert shown.data["fixes"][0]["title"] == "Assign the result to 'xs'"
