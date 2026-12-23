"""User-defined generic functions: ``func name[T, U](...)`` (proposal 0004)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from geno.diagnostics import ErrorCode
from geno.doc_generator import _render_signature_html, parse_module
from geno.js_compiler import compile_to_js, generate_dts
from geno.lsp_server import _extract_user_func_sig
from geno.parser import ParseError, ParseErrors, parse
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_js_project_output,
    _compiled_python_output,
    _compiled_python_project_output,
    _interpreter_output,
    _interpreter_project_output,
)
from geno.typechecker import TypeChecker
from geno.types import TypeError as GenoTypeError

REPO_ROOT = Path(__file__).resolve().parents[2]

SHOW = """func show[T](x: T) -> String
    example 1 -> "1"
    example "a" -> "a"
    return to_string(x)
end func

"""


def _check(source: str) -> None:
    TypeChecker().check_program(parse(source))


def _errors(source: str) -> list[GenoTypeError]:
    with pytest.raises(GenoTypeError) as info:
        _check(source)
    return list(getattr(info.value, "errors", [info.value]))


def _messages(source: str) -> str:
    return "\n".join(error.message for error in _errors(source))


def _assert_parity(source: str, expected: str) -> None:
    interp = _interpreter_output(source)
    py = _compiled_python_output(source)
    js = _compiled_js_output(source) if HAS_NODE else expected
    _assert_expected_backend_outputs(
        label="generic",
        context=source,
        expected=expected,
        interp_out=interp,
        py_out=py,
        js_out=js,
    )


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_type_parameters_are_parsed_in_order() -> None:
    program = parse(
        "func swap[A, B](p: (A, B)) -> (B, A)\n"
        "    example (1, true) -> (true, 1)\n"
        "    let (a, b): (A, B) = p\n"
        "    return (b, a)\n"
        "end func\n"
    )
    assert program.definitions[0].type_params == ["A", "B"]


def test_function_without_brackets_has_no_type_parameters() -> None:
    program = parse(
        "func f(x: Int) -> Int\n    example 1 -> 1\n    return x\nend func\n"
    )
    assert program.definitions[0].type_params == []


def test_lowercase_type_parameter_is_a_parse_error_naming_the_fix() -> None:
    with pytest.raises((ParseError, ParseErrors)) as info:
        parse("func f[t](x: t) -> t\n    example 1 -> 1\n    return x\nend func\n")
    assert "must start with an uppercase letter, like 'T'" in str(info.value)


def test_empty_type_parameter_list_is_a_parse_error() -> None:
    with pytest.raises((ParseError, ParseErrors)):
        parse("func f[](x: Int) -> Int\n    example 1 -> 1\n    return x\nend func\n")


# ---------------------------------------------------------------------------
# Typing: what callers may do
# ---------------------------------------------------------------------------


def test_each_call_instantiates_type_parameters_independently() -> None:
    _check(
        SHOW + "func main() -> Unit\n"
        "    let a: String = show(1)\n"
        '    let b: String = show("x")\n'
        "    let c: String = show([1.5])\n"
        "    print(a + b + c)\n"
        "end func\n"
    )


def test_inconsistent_arguments_for_one_type_parameter_are_rejected() -> None:
    message = _messages(
        "func same[T](a: T, b: T) -> Bool\n"
        "    example 1, 1 -> true\n"
        "    return a == b\n"
        "end func\n"
        "func main() -> Unit\n"
        '    print(same(1, "x"))\n'
        "end func\n"
    )
    assert "Argument 2 type mismatch: expected Int, got String" in message


def test_result_type_follows_the_instantiation() -> None:
    message = _messages(
        "func first_or[T](xs: List[T], fallback: T) -> T\n"
        "    example [1], 0 -> 1\n"
        "    match xs with\n"
        "        | [] -> return fallback\n"
        "        | [x, ...] -> return x\n"
        "    end match\n"
        "end func\n"
        "func main() -> Unit\n"
        '    let n: Int = first_or(["a"], "b")\n'
        "end func\n"
    )
    assert "declared type Int, but the value has type String" in message


def test_each_example_is_its_own_instantiation() -> None:
    _check(SHOW)


def test_example_mismatch_names_the_instantiated_type() -> None:
    message = _messages(
        "func pair[T](a: T, b: T) -> List[T]\n"
        '    example 1, "x" -> [1]\n'
        "    return [a, b]\n"
        "end func\n"
    )
    assert "Example input 2 type mismatch: expected Int, got String" in message


def test_generic_function_can_call_generic_functions() -> None:
    _check(
        SHOW + "func show_all[T](xs: List[T]) -> List[String]\n"
        '    example [1, 2] -> ["1", "2"]\n'
        "    return map(xs, show)\n"
        "end func\n"
        "func twice[T](x: T) -> String\n"
        '    example 1 -> "1 1"\n'
        '    return show(x) + " " + show(x)\n'
        "end func\n"
    )


def test_return_only_type_parameter_is_settled_by_the_expected_type() -> None:
    _check(
        "func empty[T]() -> List[T]\n"
        "    example () -> []\n"
        "    return []\n"
        "end func\n"
        "func main() -> Unit\n"
        "    let xs: List[String] = empty()\n"
        "    print(length(xs))\n"
        "end func\n"
    )


# ---------------------------------------------------------------------------
# Typing: the body sees an opaque type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("return x + x", "Cannot apply '+' to T and T"),
        ("if x > x then return x end if\n    return x", "Cannot apply '>' to T and T"),
        ("return 0 - x", "Cannot apply '-' to Int and T"),
    ],
)
def test_body_cannot_assume_operations_on_a_type_parameter(
    body: str, fragment: str
) -> None:
    message = _messages(
        f"func f[T](x: T) -> T\n    example 1 -> 1\n    {body}\nend func\n"
    )
    assert fragment in message


def test_body_cannot_return_a_type_parameter_as_a_concrete_type() -> None:
    message = _messages(
        "func f[T](x: T) -> Int\n    example 1 -> 1\n    return x\nend func\n"
    )
    assert "Return type mismatch: expected Int, got T" in message


def test_body_cannot_mix_two_type_parameters() -> None:
    message = _messages(
        "func f[A, B](a: A, b: B) -> A\n"
        '    example 1, "x" -> 1\n'
        "    return b\n"
        "end func\n"
    )
    assert "Return type mismatch: expected A, got B" in message


def test_body_cannot_pass_a_type_parameter_to_a_concrete_parameter() -> None:
    message = _messages(
        "func inc(x: Int) -> Int\n"
        "    example 1 -> 2\n"
        "    return x + 1\n"
        "end func\n"
        "func f[T](x: T) -> Int\n"
        "    example 1 -> 2\n"
        "    return inc(x)\n"
        "end func\n"
    )
    assert "Argument 1 type mismatch: expected Int, got T" in message


def test_type_parameter_cannot_be_a_hash_key_without_a_bound() -> None:
    message = _messages(
        "func uniq[T](xs: List[T]) -> List[T]\n"
        "    example [1, 1] -> [1]\n"
        "    let s: Set[T] = set_from_list(xs)\n"
        "    return set_to_list(s)\n"
        "end func\n"
    )
    assert "Declare the bound: [T: Hash]" in message


def test_body_may_compare_print_and_store_type_parameter_values() -> None:
    _check(
        "func describe[T](x: T, y: T) -> String\n"
        '    example 1, 1 -> "1 equals 1"\n'
        "    if x == y then\n"
        '        return f"{x} equals {y}"\n'
        "    end if\n"
        "    return to_string([x, y])\n"
        "end func\n"
        "func boxed[T](x: T) -> Option[(T, List[T])]\n"
        "    example 1 -> Some((1, [1]))\n"
        "    let wrap = fn(v: T) -> [v]\n"
        "    let out: List[T] = wrap(x)\n"
        "    return Some((x, out))\n"
        "end func\n"
    )


# ---------------------------------------------------------------------------
# Typing: the type parameter list itself (E320)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "fragment"),
    [
        ("func f[T, T](x: T) -> T", "Duplicate type parameter 'T'"),
        ("func f[String](x: String) -> String", "same name as the type 'String'"),
        ("func f[T](x: Int) -> Int", "is not used in any parameter type"),
    ],
)
def test_invalid_type_parameter_lists_report_e320(header: str, fragment: str) -> None:
    errors = _errors(f"{header}\n    example 1 -> 1\n    return x\nend func\n")
    matching = [error for error in errors if fragment in error.message]
    assert matching, [error.message for error in errors]
    assert matching[0].error_code == ErrorCode.TYPE_GENERIC_PARAMS


def test_type_parameter_may_not_shadow_a_user_type() -> None:
    message = _messages(
        "type Point = Point(x: Int)\n"
        "func f[Point](p: Point) -> Point\n"
        "    example Point(1) -> Point(1)\n"
        "    return p\n"
        "end func\n"
    )
    assert "same name as the type 'Point'" in message


def test_a_taken_type_parameter_name_is_not_suggested() -> None:
    message = _messages(
        "type T = A | B\ntype U = C | D\n"
        "func f[T, V](x: T, y: V) -> T\n    example 1, 2 -> 1\n    return x\nend func\n"
    )
    assert "same name as the type 'T'; choose another name, such as 'W'" in message


def test_entrypoint_cannot_be_generic() -> None:
    errors = _errors("func main[T]() -> Unit\n    print(1)\nend func\n")
    assert any(
        error.error_code == ErrorCode.TYPE_GENERIC_PARAMS
        and "entrypoint" in error.message
        for error in errors
    )


def test_impl_method_cannot_declare_type_parameters() -> None:
    message = _messages(
        "trait Show\n"
        "    func show(self: Self) -> String\n"
        "end trait\n"
        "type P = P(x: Int)\n"
        "impl Show for P\n"
        "    func show[T](self: P) -> String\n"
        '        example P(1) -> "P"\n'
        '        return "P"\n'
        "    end func\n"
        "end impl\n"
    )
    assert "Impl method 'show' cannot declare type parameters" in message


# ---------------------------------------------------------------------------
# Typing: generic functions used as values (E321)
# ---------------------------------------------------------------------------


def test_generic_function_value_is_instantiated_by_its_context() -> None:
    _check(
        SHOW + "func apply[A, B](f: (A) -> B, x: A) -> B\n"
        "    example fn(v: Int) -> v + 1, 1 -> 2\n"
        "    return f(x)\n"
        "end func\n"
        "func main() -> Unit\n"
        "    let s: (Float) -> String = show\n"
        "    let fs: List[(Int) -> String] = [show]\n"
        "    print(map([1.5], show))\n"
        "    print(apply(show, 2.5))\n"
        "    print(s(1.0) + fs[0](1))\n"
        "end func\n"
    )


def test_uninstantiated_generic_function_value_reports_e321() -> None:
    errors = _errors(SHOW + "func main() -> Unit\n    print(map([], show))\nend func\n")
    assert [error.error_code for error in errors] == [ErrorCode.TYPE_GENERIC_INFERENCE]
    assert "Cannot infer the type argument T of generic function 'show'" in (
        errors[0].message
    )


def test_unannotated_binding_of_a_generic_function_reports_one_error() -> None:
    errors = _errors(SHOW + "func main() -> Unit\n    let f = show\nend func\n")
    assert len(errors) == 1
    assert "add an explicit type annotation" in errors[0].message


def test_local_binding_shadowing_a_generic_function_is_not_generic() -> None:
    _check(
        SHOW + "func main() -> Unit\n"
        "    let show = fn(x: Int) -> x\n"
        "    let f = show\n"
        "    print(f(1))\n"
        "end func\n"
    )


# ---------------------------------------------------------------------------
# Execution and backend parity
# ---------------------------------------------------------------------------


def test_generic_functions_run_identically_on_every_backend() -> None:
    _assert_parity(
        "func first_or[T](xs: List[T], fallback: T) -> T\n"
        "    example [1, 2], 0 -> 1\n"
        '    example [], "none" -> "none"\n'
        "    match xs with\n"
        "        | [] -> return fallback\n"
        "        | [x, ...] -> return x\n"
        "    end match\n"
        "end func\n"
        "func swap[A, B](p: (A, B)) -> (B, A)\n"
        '    example (1, "x") -> ("x", 1)\n'
        "    let (a, b): (A, B) = p\n"
        "    return (b, a)\n"
        "end func\n"
        "func count_if[T](xs: List[T], pred: (T) -> Bool) -> Int\n"
        "    example [1, 2, 3], fn(x: Int) -> x > 1 -> 2\n"
        "    var n = 0\n"
        "    for x: T in xs do\n"
        "        if pred(x) then\n"
        "            n = n + 1\n"
        "        end if\n"
        "    end for\n"
        "    return n\n"
        "end func\n"
        "func main() -> Unit\n"
        "    print(first_or([3, 4], 0))\n"
        '    print(first_or([], "empty"))\n'
        "    print(swap((1, true)))\n"
        '    print(count_if(["a", "bb", "ccc"], fn(s: String) -> length(s) > 1))\n'
        "end func\n",
        "3\nempty\n(true, 1)\n2\n",
    )


def test_float_passed_through_a_type_parameter_formats_as_float_everywhere() -> None:
    """JavaScript formats numbers by static type, so it specializes the body."""
    _assert_parity(
        "type Box[T] = Box(value: T)\n" + SHOW + "func boxed[T](x: T) -> Box[T]\n"
        "    example 1 -> Box(1)\n"
        "    return Box(x)\n"
        "end func\n"
        "func show_both[T](xs: List[T]) -> String\n"
        '    example [1] -> "[1] / 1"\n'
        '    return f"{xs} / {xs[0]}"\n'
        "end func\n"
        "func main() -> Unit\n"
        "    print(show(2.0))\n"
        "    print(show(2))\n"
        "    print(show(Some(6.0)))\n"
        "    print(show_both([1.0, 2.5]))\n"
        "    print(show(boxed(3.0)))\n"
        "    print(map([1.0, 2.0], show))\n"
        "    let s: (Float) -> String = show\n"
        "    print(s(5.0))\n"
        "end func\n",
        "2.0\n2\nSome(value: 6.0)\n[1.0, 2.5] / 1.0\nBox(value: 3.0)\n"
        '["1.0", "2.0"]\n5.0\n',
    )


def test_generic_calls_inside_generic_bodies_carry_the_instantiation() -> None:
    _assert_parity(
        SHOW + "func show_twice[T](x: T) -> String\n"
        '    example 1 -> "1,1"\n'
        '    return show(x) + "," + show(x)\n'
        "end func\n"
        "func apply[A, B](f: (A) -> B, x: A) -> B\n"
        "    example fn(v: Int) -> v + 1, 1 -> 2\n"
        "    return f(x)\n"
        "end func\n"
        "func last[T](xs: List[T]) -> String\n"
        '    example [1, 2] -> "2"\n'
        "    match xs with\n"
        '        | [] -> return "empty"\n'
        "        | [x] -> return show(x)\n"
        "        | [_, ...rest] -> return last(rest)\n"
        "    end match\n"
        "end func\n"
        "func main() -> Unit\n"
        "    print(show_twice(1.0))\n"
        "    print(show_twice(1))\n"
        "    print(apply(show, 2.0))\n"
        "    print(last([1.0, 2.0, 3.0]))\n"
        "end func\n",
        "1.0,1.0\n1,1\n2.0\n3.0\n",
    )


def test_an_erased_generic_body_calls_a_float_copy() -> None:
    """`wrap(1)` uses the erased `wrap`, whose body still divides Floats."""
    _assert_parity(
        "func divide_by[T: Num](a: T, b: T) -> T\n"
        "    example (6, 3) -> 2\n"
        "    return a / b\n"
        "end func\n\n"
        "func wrap[T](x: T) -> Float\n"
        "    example 1 -> 4.5\n"
        "    return divide_by(9.0, 2.0)\n"
        "end func\n\n"
        "func main() -> Unit\n"
        "    print(wrap(1))\n"
        "end func\n",
        "4.5\n",
    )


def test_polymorphic_recursion_keeps_float_formatting() -> None:
    _assert_parity(
        "func nest[T](x: T, depth: Int) -> String\n"
        '    example 1, 0 -> "1"\n'
        "    if depth == 0 then\n"
        "        return to_string(x)\n"
        "    end if\n"
        "    return nest([x], depth - 1)\n"
        "end func\n"
        "func main() -> Unit\n"
        "    print(nest(1.0, 3))\n"
        "end func\n",
        "[[[1.0]]]\n",
    )


def test_type_that_recurs_at_growing_arguments_is_displayed_everywhere() -> None:
    _assert_parity(
        "type N[A] = Nil | Cons(x: A, rest: N[List[A]])\n"
        "type Perfect[A] = Zero(x: A) | Succ(p: Perfect[(A, A)])\n"
        "func main() -> Unit\n"
        "    let n: N[Float] = Cons(1.0, Cons([2.0], Nil))\n"
        "    print(n)\n"
        '    print(f"{n == n} {n}")\n'
        "    let p: Perfect[Float] = Succ(Succ(Zero(((1.0, 2.0), (3.0, 4.0)))))\n"
        "    print(p)\n"
        "end func\n",
        "Cons(x: 1.0, rest: Cons(x: [2.0], rest: Nil))\n"
        "true Cons(x: 1.0, rest: Cons(x: [2.0], rest: Nil))\n"
        "Succ(p: Succ(p: Zero(x: ((1.0, 2.0), (3.0, 4.0)))))\n",
    )


APPLY = """func id[T](x: T) -> T
    example 1 -> 1
    return x
end func
@untested("test")
func wrap[T](x: T) -> List[T]
    return [x]
end func
@untested("test")
func ap[T](f: (T) -> T, x: T) -> T
    return f(x)
end func
@untested("test")
func ap2[T](f: (T, T) -> T, x: T) -> T
    return f(x, x)
end func
@untested("test")
func pa2[T](x: T, f: (T, T) -> T) -> T
    return f(x, x)
end func
@untested("test")
func ap_list[T](f: (T) -> List[T], x: T) -> List[T]
    return f(x)
end func
"""


def test_generic_function_may_come_before_the_argument_that_fixes_its_type() -> None:
    _assert_parity(
        APPLY + "func main() -> Unit\n"
        "    print(ap(id, 3))\n"
        '    print(ap(id, "a"))\n'
        "    print(ap2(max, 3.0))\n"
        "    print(pa2(3, max))\n"
        "    print(ap_list(wrap, 2.0))\n"
        "    print(3 |> ap(id, _))\n"
        "end func\n",
        "3\na\n3.0\n3\n[2.0]\n3\n",
    )


CALLED_AT_ONCE = """type Shower[T] = Shower(show: (T) -> String)

@untested("returns a function")
func same[T](x: T) -> T
    return x
end func

@untested("returns a function")
func shower[T]() -> (T) -> String
    return fn(x: T) -> f"{x}"
end func

@untested("returns a function")
func later[T](f: (T) -> String) -> () -> (T) -> String
    return fn() -> f
end func

@untested("returns a function")
func chain[A, B, C](f: (A) -> B, g: (B) -> C) -> (A) -> C
    return fn(x: A) -> g(f(x))
end func

@untested("returns a function")
func halver[T: Num]() -> (T) -> T
    return fn(x: T) -> x / 2
end func

@untested("returns a function")
func curried[A, B]() -> (A) -> (B) -> String
    return fn(a: A) -> labels(a)
end func

@untested("returns a function")
func labels[A, B](a: A) -> (B) -> String
    return fn(b: B) -> f"{a} {b}"
end func

@untested("returns a function")
async func promised[T: Num]() -> (T) -> T
    return halver()
end func

@untested("returns a function")
func possible[T: Num]() -> Option[(T) -> T]
    return Some(halver())
end func

@untested("propagates")
func half_of_five() -> Option[Float]
    return Some(possible()?(5.0))
end func

@untested("takes a function")
func used_at[A, B](f: (A) -> B, x: A) -> B
    return f(x)
end func

@untested("returns a function")
func nested[T](x: T) -> String
    return same(to_string)(x) + shower()(x)
end func

"""


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("same(to_string)(4.0)", "4.0"),
        ("same(to_string)([4.0])", "[4.0]"),
        ("same(to_string)((4.0, 1))", "(4.0, 1)"),
        ("shower()(4.0)", "4.0"),
        ("shower()(4)", "4"),
        ("later(to_string)()(4.0)", "4.0"),
        ("same(shower)()(4.0)", "4.0"),
        ("chain(to_string, to_upper)(4.0)", "4.0"),
        ("Shower(to_string).show(4.0)", "4.0"),
        ("same(Shower(shower())).show(4.0)", "4.0"),
        ("[to_string, shower()][0](4.0)", "4.0"),
        ("[to_string, shower()][1](4.0)", "4.0"),
        ("(1, same(to_string)).1(4.0)", "4.0"),
        ("unwrap(Some(to_string))(4.0)", "4.0"),
        ("4.0 |> (same(to_string))", "4.0"),
        ("halver()(5.0)", "2.5"),
        ("halver()(5)", "2"),
        ("nested(4.0)", "4.04.0"),
        ("(await promised())(5.0)", "2.5"),
        ("half_of_five()", "Some(value: 2.5)"),
        ("([shower()] + [shower()])[1](4.0)", "4.0"),
        # The value taken out of a list, a record or a tuple is passed on.
        ("later([to_string, shower()][1])()(4.0)", "4.0"),
        ("later(Shower(shower()).show)()(4.0)", "4.0"),
        ("(1, to_string).1 |> used_at(4.0)", "4.0"),
        # A tuple's elements do not share a type parameter: halver takes a Num.
        ('(to_string, halver()).0("a")', "a"),
        ('same((halver(), to_string)).1("a")', "a"),
        # The other element of a literal says what the open one is.
        ("[same, fn(x: Float) -> x / 2][1](4)", "2.0"),
        ("[halver(), fn(x: Float) -> x / 2][1](4)", "2.0"),
        ('{"a": same, "b": fn(x: Float) -> x}["a"](4)', "4.0"),
        # Each of the calls settles one of the type parameters.
        ("curried()(4.0)(2.0)", "4.0 2.0"),
        ("same(curried)()(4)(2.0)", "4 2.0"),
        ("[curried()][0](4.0)(2.0)", "4.0 2.0"),
        ("(4.0 |> labels)(2.0)", "4.0 2.0"),
        ("(4 |> same |> labels)((2.0, 1))", "4 (2.0, 1)"),
    ],
)
def test_the_call_of_a_returned_function_settles_its_type(
    expression: str, expected: str
) -> None:
    main = f"func main() -> Unit\n    print({expression})\nend func\n"
    _assert_parity(CALLED_AT_ONCE + main, f"{expected}\n")


def test_the_call_of_a_returned_function_checks_its_bounds() -> None:
    main = 'func main() -> Unit\n    print(halver()("a"))\nend func\n'
    (error,) = _errors(CALLED_AT_ONCE + main)
    assert error.error_code == ErrorCode.TYPE_UNSATISFIED_BOUND


@pytest.mark.parametrize(
    "functions",
    [
        "[same, fn(x: Float) -> x / 2][1]",
        "[shower(), fn(x: Float) -> to_string(x)][1]",
        '{"a": same, "b": fn(x: Float) -> x / 2}["b"]',
    ],
)
def test_a_function_in_a_literal_takes_what_the_other_elements_take(
    functions: str,
) -> None:
    main = f'func main() -> Unit\n    print({functions}("a"))\nend func\n'
    assert "Argument 1 type mismatch: expected Float, got String" in _messages(
        CALLED_AT_ONCE + main
    )


@pytest.mark.parametrize(
    "expression, message",
    [
        ('ap2(max, "a")', "Argument 2 type mismatch: expected Num, got String"),
        (
            'pa2("a", max)',
            "expected (String, String) -> String, got (Num, Num) -> Num",
        ),
        ('max |> ap2("a")', "expected Num, got String"),
    ],
)
def test_numeric_builtin_as_a_value_still_needs_numbers(
    expression: str, message: str
) -> None:
    source = f"{APPLY}func main() -> Unit\n    let r = {expression}\nend func\n"
    assert message in _messages(source)


def test_parameter_named_num_is_an_ordinary_parameter() -> None:
    _assert_parity(
        "type Box[Num] = Box(v: Num)\n"
        '@untested("test")\n'
        "func same[Num](x: Num) -> Num\n    return x\nend func\n"
        "func main() -> Unit\n"
        '    print(same("a"))\n'
        '    print(Box("a"))\n'
        "end func\n",
        'a\nBox(v: "a")\n',
    )


def test_generic_functions_cross_module_boundaries() -> None:
    lib = (
        "export func show[T](x: T) -> String\n"
        '    example 1 -> "<1>"\n'
        "    return wrap(x)\n"
        "end func\n"
        "func wrap[T](x: T) -> String\n"
        '    example 1 -> "<1>"\n'
        '    return "<" + to_string(x) + ">"\n'
        "end func\n"
        "export func pair[A, B](a: A, b: B) -> (A, B)\n"
        '    example 1, "x" -> (1, "x")\n'
        "    return (a, b)\n"
        "end func\n"
    )
    main = (
        "import Lib\n"
        "func main() -> Unit\n"
        "    print(show(2.0))\n"
        "    print(Lib.show(3.0))\n"
        '    print(Lib.pair(1.0, "a"))\n'
        "    print(map([4.0], Lib.show))\n"
        "    print(show(5))\n"
        "end func\n"
    )
    expected = '<2.0>\n<3.0>\n(1.0, "a")\n["<4.0>"]\n<5>\n'
    modules = {"Lib": lib}
    interp = _interpreter_project_output(main, modules)
    py = _compiled_python_project_output(main, modules)
    js = _compiled_js_project_output(main, modules) if HAS_NODE else expected
    _assert_expected_backend_outputs(
        label="generic project",
        context=main,
        expected=expected,
        interp_out=interp,
        py_out=py,
        js_out=js,
    )


def _cli_outputs(tmp_path: Path, source: str) -> dict[str, str]:
    """Run *source* through `geno` the way a user does, on every backend."""
    program = tmp_path / "Main.geno"
    program.write_text(source, encoding="utf-8")
    outputs = {}
    interp = subprocess.run(
        [
            sys.executable,
            "-m",
            "geno",
            "run",
            "--unsafe",
            "--cap",
            "print",
            str(program),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO_ROOT,
    )
    assert interp.returncode == 0, interp.stderr
    outputs["interpreter"] = interp.stdout
    targets = [("python", "py", [sys.executable])]
    if HAS_NODE:
        targets.append(("js", "js", ["node"]))
    for target, suffix, runner in targets:
        artifact = tmp_path / f"out.{suffix}"
        compiled = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "compile",
                str(program),
                "--target",
                "python" if target == "python" else "js",
                "-o",
                str(artifact),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=REPO_ROOT,
        )
        assert compiled.returncode == 0, compiled.stderr
        ran = subprocess.run(
            [*runner, str(artifact), "--cap", "print"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert ran.returncode == 0, ran.stderr
        outputs[target] = ran.stdout
    return outputs


def test_generic_standard_library_works_at_any_element_type(tmp_path: Path) -> None:
    outputs = _cli_outputs(
        tmp_path,
        "import List\n"
        "import Option as O\n"
        "import Result\n"
        "func main() -> Unit\n"
        '    print(List.zip(["a", "b"], [1.5, 2.0]))\n'
        "    print(List.map([1.0, 2.0], fn(x: Float) -> x * 2.0))\n"
        '    print(List.find(["x", "yy"], fn(s: String) -> s == "yy"))\n'
        "    print(O.map(Some(2.0), fn(x: Float) -> [x]))\n"
        '    print(Result.map_err(Err("bad"), fn(s: String) -> to_upper(s)))\n'
        "end func\n",
    )
    expected = (
        '[("a", 1.5), ("b", 2.0)]\n[2.0, 4.0]\nSome(value: "yy")\n'
        'Some(value: [2.0])\nErr(error: "BAD")\n'
    )
    assert outputs == dict.fromkeys(outputs, expected)


def test_pipeline_stages_instantiate_generic_functions(tmp_path: Path) -> None:
    """A stage is a call: its substitution settles the stage and its callbacks."""
    outputs = _cli_outputs(
        tmp_path,
        "import List\n" + SHOW + "func scale[T: Num](x: T, k: T) -> T\n"
        "    example 2, 3 -> 6\n"
        "    return x * k\n"
        "end func\n"
        "func half[T: Num](x: T) -> T\n"
        "    example 5 -> 2\n"
        "    return x / 2\n"
        "end func\n"
        "func main() -> Unit\n"
        "    print([1, 2] |> List.take(1))\n"
        "    print(1 |> show)\n"
        "    print([1, 2] |> map(show))\n"
        "    print(1.5 |> scale(2.0))\n"
        "    print(5.0 |> half)\n"
        "    print([5.0] |> map(half))\n"
        "end func\n",
    )
    expected = '[1]\n1\n["1", "2"]\n3.0\n2.5\n[2.5]\n'
    assert outputs == dict.fromkeys(outputs, expected)


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("to_string |> at_four", "4.0"),
        ("show |> at_four", "4.0"),
        ("shower() |> at_four", "4.0"),
        ("to_string |> used_at(4.0)", "4.0"),
        ("to_string |> same |> same |> at_four", "4.0"),
        ("to_string |> chain(to_upper) |> at_four", "4.0"),
        ("(to_string |> same)(4.0)", "4.0"),
        ("(shower() |> chain(_, to_upper) |> same)([4.0])", "[4.0]"),
        ("at_four(to_string |> same)", "4.0"),
        ("4.0 |> (to_string |> same)", "4.0"),
    ],
)
def test_a_piped_function_is_typed_by_the_stage_that_takes_it(
    expression: str, expected: str
) -> None:
    _assert_parity(
        SHOW + CALLED_AT_ONCE + '@untested("takes a function")\n'
        "func at_four(f: (Float) -> String) -> String\n    return f(4.0)\nend func\n"
        f"func main() -> Unit\n    print({expression})\nend func\n",
        f"{expected}\n",
    )


# ---------------------------------------------------------------------------
# JavaScript specialization and tooling surfaces
# ---------------------------------------------------------------------------


def test_js_emits_no_copies_when_no_float_passes_through() -> None:
    js = compile_to_js(
        SHOW + "func main() -> Unit\n"
        '    print(show(1) + show("a") + show([true]))\n'
        "end func\n"
    )
    assert "show$g" not in js


def test_js_emits_one_copy_per_float_shape() -> None:
    js = compile_to_js(
        SHOW + "func main() -> Unit\n"
        "    print(show(1.0) + show(2.0) + show([1.0]) + show(1))\n"
        "end func\n"
    )
    assert "function show$g1(" in js
    assert "function show$g2(" in js
    assert "function show$g3(" not in js


def test_typescript_declarations_declare_type_parameters() -> None:
    dts = generate_dts(
        parse(
            "func zip_with[A, B](a: List[A], b: B) -> (A, B)\n"
            "    example [1], 2 -> (1, 2)\n"
            "    return (a[0], b)\n"
            "end func\n"
        )
    )
    assert "export declare function zip_with<A, B>(a: Array<A>, b: B): [A, B];" in dts


def test_editor_signature_help_shows_type_parameters() -> None:
    label, params = _extract_user_func_sig("show", SHOW)
    assert label == "show[T](x: T) -> String"
    assert len(params) == 1


def test_generated_docs_show_type_parameters() -> None:
    module = parse_module(SHOW, "Show.geno")
    signature = _render_signature_html(module.functions[0])
    text = re.sub(r"<[^>]+>", "", signature)
    assert text == "func show[T](x: T) -> String"
