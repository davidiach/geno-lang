"""Types inferred from context: lambda parameters, loop variables, destructuring.

Proposal 0007.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from geno.ast_nodes import InferredType
from geno.diagnostics import ErrorCode
from geno.parser import parse
from geno.test_runner import run_test_suite
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)
from geno.typechecker import TypeChecker
from geno.types import TypeError as GenoTypeError


def _check(source: str) -> None:
    TypeChecker().check_program(parse(source))


def _errors(source: str) -> list[GenoTypeError]:
    with pytest.raises(GenoTypeError) as info:
        _check(source)
    return list(getattr(info.value, "errors", [info.value]))


def _main(body: str) -> str:
    return "func main() -> Unit\n" + body + "end func\n"


def _assert_parity(source: str, expected: str) -> None:
    interp = _interpreter_output(source)
    py = _compiled_python_output(source)
    js = _compiled_js_output(source) if HAS_NODE else expected
    _assert_expected_backend_outputs(
        label="contextual inference",
        context=source,
        expected=expected,
        interp_out=interp,
        py_out=py,
        js_out=js,
    )


def test_omitted_types_parse_as_inferred() -> None:
    body = (
        parse(
            _main(
                "    let f = fn(x, y: Int) -> y\n"
                "    for x in [1] do\n"
                "        print(x)\n"
                "    end for\n"
                "    let ys = [x for x in [1]]\n"
                "    let (a, b) = (1, 2)\n"
            )
        )
        .definitions[0]
        .body
    )
    assert isinstance(body[0].value.params[0].param_type, InferredType)
    assert not isinstance(body[0].value.params[1].param_type, InferredType)
    assert isinstance(body[1].var_type, InferredType)
    assert isinstance(body[2].value.var_type, InferredType)
    assert isinstance(body[3].type_annotation, InferredType)


def test_function_parameters_still_require_types() -> None:
    with pytest.raises(Exception, match="Expected ':'"):
        parse("func f(x) -> Int\n    example 1 -> 1\n    return x\nend func\n")


@pytest.mark.parametrize(
    "statement",
    [
        "print(map([1, 2], fn(x) -> x * 2))",
        "print([1, 2].map(fn(x) -> x * 2).filter(fn(x) -> x > 2))",
        "print([1, 2].fold(initial: 0, reducer: fn(acc, x) -> acc + x))",
        "let inc: (Int) -> Int = fn(x) -> x + 1",
        "var dec: (Int) -> Int = fn(x) -> x - 1",
        "print(sort_by([3, 1], fn(x) -> 0 - x))",
        # Pipeline stages: the piped value fixes the lambda's types.
        "print([1, 2] |> filter(_, fn(x) -> x > 1))",
        "print([1, 2] |> map(fn(x) -> x * 2) |> map(_, fn(y) -> to_string(y)))",
        "print([1, 2] |> fold(_, 0, fn(acc, x) -> acc + x))",
    ],
)
def test_lambda_parameters_take_their_type_from_context(statement: str) -> None:
    _check(_main(f"    {statement}\n"))


def test_lambda_is_checked_after_the_arguments_that_fix_its_types() -> None:
    _check(
        "func apply[A, B](f: (A) -> B, x: A) -> B\n"
        "    example fn(v: Int) -> v + 1, 1 -> 2\n"
        "    return f(x)\n"
        "end func\n" + _main("    print(apply(fn(x) -> x * 2, 21))\n")
    )


def test_returned_lambda_takes_the_declared_return_type() -> None:
    _check(
        '@untested("returns a closure")\n'
        "func adder(n: Int) -> (Int) -> Int\n"
        "    return fn(x) -> x + n\n"
        "end func\n"
    )


def test_constructor_field_types_a_lambda() -> None:
    _check(
        "type Handler = Handler(name: String, run: (Int) -> Int)\n"
        + _main('    let h = Handler("x", fn(v) -> v + 1)\n    print(h.run(1))\n')
    )


def test_inferred_parameter_is_really_typed() -> None:
    errors = _errors(_main('    print(map([1, 2], fn(x) -> x + "a"))\n'))
    assert "Cannot apply '+' to Int and String" in errors[0].message


@pytest.mark.parametrize(
    "statement",
    ["let f = fn(x) -> x + 1", "print(map([], fn(y) -> y))"],
)
def test_lambda_without_context_reports_one_error(statement: str) -> None:
    errors = _errors(_main(f"    {statement}\n"))
    assert len(errors) == 1
    assert errors[0].error_code == ErrorCode.TYPE_GENERIC_INFERENCE
    assert "annotate it, as in" in errors[0].message


def test_for_and_comprehension_variables_take_the_element_type() -> None:
    errors = _errors(
        _main(
            '    for x in ["a"] do\n'
            "        print(x + 1)\n"
            "    end for\n"
            '    print([y * 2 for y in ["b"]])\n'
        )
    )
    assert len(errors) == 2
    assert all("String and Int" in error.message for error in errors)


def test_destructuring_takes_the_tuple_types() -> None:
    errors = _errors(_main('    let (a, b) = (1, "two")\n    print(a + b)\n'))
    assert "Cannot apply '+' to Int and String" in errors[0].message


def test_destructuring_a_non_tuple_is_rejected() -> None:
    errors = _errors(_main("    let (a, b) = [1, 2]\n"))
    assert "requires a tuple type, got List[Int]" in errors[0].message


def test_inferred_programs_run_identically_on_every_backend() -> None:
    _assert_parity(
        "func apply[A, B](f: (A) -> B, x: A) -> B\n"
        "    example fn(v: Int) -> v + 1, 1 -> 2\n"
        "    return f(x)\n"
        "end func\n"
        + _main(
            "    let xs = [3, 1, 2]\n"
            "    print(xs.map(fn(x) -> x * 10).filter(fn(x) -> x > 10))\n"
            "    print(map(xs, fn(x) -> x * 1.5))\n"
            "    print(xs.fold(initial: 0, reducer: fn(acc, x) -> acc + x))\n"
            "    print(apply(fn(x) -> x * 2, 21))\n"
            "    var total = 0\n"
            "    for x in xs do\n"
            "        total = total + x\n"
            "    end for\n"
            "    print(total)\n"
            "    print([x * x for x in xs if x > 1])\n"
            '    let (a, b) = (1, "two")\n'
            "    print(b + to_string(a))\n"
            "    print(xs.map(fn(x) do\n"
            "        if x > 1 then\n"
            '            return "big"\n'
            "        end if\n"
            '        return "small"\n'
            "    end fn))\n"
        ),
        '[30, 20]\n[4.5, 1.5, 3.0]\n6\n42\n6\n[9, 4]\ntwo1\n["big", "small", "big"]\n',
    )


def test_the_expected_result_types_an_empty_start_value() -> None:
    """`[]`, `{}`, `None` and `Ok(0)` leave a part of `acc` open."""
    _assert_parity(
        """type Chain[T] = End | Link(head: T, rest: Chain[T])

func squares(xs: List[Int]) -> List[Int]
    example [1, 2] -> [1, 4]
    return xs.fold([], fn(acc, x) -> acc + [x * x])
end func

func reversed(xs: List[Float]) -> Chain[Float]
    example [] -> End
    return xs.fold(End, fn(acc, x) -> Link(x, acc))
end func

func lengths(words: List[String]) -> Map[String, Int]
    example ["a"] -> {"a": 1}
    return words.fold({}, fn(acc, word) -> acc.insert(word, word.length()))
end func

func main() -> Unit with io
    print(squares([1, 2, 3]))
    print(reversed([1.0, 2.5]))
    print(lengths(["a", "bcd"]))
    let halves: List[Float] = fold(
        list: [1, 3], initial: [], reducer: fn(acc, x) -> acc + [x / 2.0]
    )
    print(halves)
    var best: Option[Int] = [3, 4].fold(None, fn(acc, x) -> Some(acc.unwrap_or(0) + x))
    print(best)
    let sum: Result[Int, String] = [3, 4].fold(Ok(0), fn(acc, x) -> match acc with
        | Ok(n) -> Ok(n + x)
        | Err(e) -> Err(e + "!")
    end match)
    print(sum)
    let pair: (Int, List[String]) = [3, 4].fold((0, []), fn(acc, x) -> match acc with
        | (n, seen) -> (n + x, seen + [to_string(x)])
    end match)
    print(pair)
    let piped: List[Int] = [1, 2] |> map(fn(x) -> x + 1) |> fold([], fn(acc, x) -> [x] + acc)
    print(piped)
    print(squares([4].fold([], fn(acc, x) -> acc + [x, x])))
end func
""",
        "[1, 4, 9]\n"
        "Link(head: 2.5, rest: Link(head: 1.0, rest: End))\n"
        '{"a": 1, "bcd": 3}\n'
        "[0.5, 1.5]\n"
        "Some(value: 7)\n"
        "Ok(value: 7)\n"
        '(7, ["3", "4"])\n'
        "[3, 2]\n"
        "[16, 16]\n",
    )


def test_a_lambda_waits_for_the_lambda_that_decides_its_parameters() -> None:
    _assert_parity(
        """func compose[A, B, C](g: (B) -> C, f: (A) -> B, a: A) -> C
    example fn(x: Int) -> x, fn(x: Int) -> x, 1 -> 1
    return g(f(a))
end func

func main() -> Unit with io
    print(compose(g: fn(text) -> text + "!", f: fn(n) -> to_string(n * 2), a: 21))
end func
""",
        "42!\n",
    )


def test_the_arguments_decide_before_the_expected_result() -> None:
    """A start value of 0 stays an Int, and the sum divides as one."""
    _assert_parity(
        _main(
            "    let halved: Float = [3, 4].fold(0, fn(acc, x) -> (acc + x) / 2)\n"
            "    print(halved)\n"
        ),
        "2.0\n",
    )


@pytest.mark.parametrize(
    ("start", "known"),
    [("[]", "List[_]"), ("{}", "Map[_, _]"), ("None", "Option[_]")],
)
def test_an_open_start_value_shows_what_is_known(start: str, known: str) -> None:
    [error] = _errors(_main(f"    let all = [1].fold({start}, fn(acc, x) -> acc)\n"))
    assert error.error_code == ErrorCode.TYPE_GENERIC_INFERENCE
    assert f"which gives only {known}; annotate it" in error.message


@pytest.mark.parametrize(
    "call",
    [
        "[0.5].fold(0, fn(acc, x) -> acc + x)",
        "fold(list: [0.5], initial: 0, reducer: fn(acc, x) -> acc + x)",
        "[0.5] |> fold(0, fn(acc, x) -> acc + x)",
    ],
)
def test_an_int_start_value_for_a_float_says_to_write_it_as_one(call: str) -> None:
    [error] = _errors(_main(f"    let sum: Float = {call}\n"))
    assert "The argument 0 makes it Int: write 0.0 for a Float" in error.message
    _check(_main(f"    let sum: Float = {call.replace('0,', '0.0,')}\n"))


CONTEXTS = """type Handler = Handler(name: String, run: (Int) -> Int)
type Cell[T] = Cell(value: T, show: (T) -> String)
type Opt = Opt(f: (Int) -> Int = fn(x) -> x + 100)
trait Runs
    func run_with(self: Self, f: (Int) -> Int) -> Int
end trait
impl Runs for Handler
    func run_with(self: Handler, f: (Int) -> Int) -> Int
        example Handler("a", fn(x) -> x), fn(x) -> x + 1 -> 2
        return f(self.run(1))
    end func
end impl
func apply(xs: List[Int], f: (Int) -> Int = fn(x) -> x * 3) -> List[Int]
    example [1, 2], fn(x) -> x + 1 -> [2, 3]
    example [1, 2] -> [3, 6]
    return xs.map(f)
end func
func each[T, U](xs: List[T], f: (T) -> U) -> List[U]
    example [1, 2], fn(x) -> x + 1 -> [2, 3]
    example ["a"], fn(x) -> x + "!" -> ["a!"]
    return xs.map(f)
end func
func first(f: (Int) -> Int) -> Int
    example fn(x) -> x + 1 -> 2
    return f(1)
end func
func all_at(fs: List[(Int) -> Int], n: Int) -> List[Int]
    example [fn(x) -> x + 1, fn(x) -> x * 2], 3 -> [4, 6]
    return fs.map(fn(f) -> f(n))
end func
@untested("returns a closure")
func pick(up: Bool) -> (Int) -> (Int) -> Int
    return if up then fn(a) -> fn(b) -> a + b else fn(a) do
        return fn(b) -> a - b
    end fn end if
end func
func main() -> Unit with io, mutation
    let ops: Map[String, (Int, Int) -> Int] = {"+": fn(a, b) -> a + b, "-": fn(a, b) -> a - b}
    for name in ["+", "-"] do
        if let Some(op) = ops.get(name) then
            print(op(5, 3))
        end if
    end for
    let fs: List[(Int) -> Int] = [fn(x) -> x + 1, fn(x) -> x * 2]
    print(fs.map(fn(f) -> f(10)))
    let more: List[(Int) -> Int] = fs + [fn(x) -> x - 1]
    print(all_at(more, 7))
    let pair: (String, (Float) -> Float) = ("half", fn(x) -> x / 2)
    let (label, half) = pair
    print(half(3.0))
    let (n2, twice): (Int, (Int) -> Int) = (1, fn(x) -> x * 2)
    print(twice(n2))
    let maybe: Option[(Int) -> Int] = Some(fn(x) -> x + 5)
    match maybe with
        | Some(f) -> print(f(1))
        | None -> print("none")
    end match
    let r: Result[(Int) -> Int, String] = Ok(fn(x) -> x + 6)
    match r with
        | Ok(f) -> print(f(1))
        | Err(e) -> print(e)
    end match
    let add: (Int) -> (Int) -> Int = fn(a) -> fn(b) -> a + b
    print(add(1)(2))
    print(pick(true)(5)(3))
    print(pick(false)(5)(3))
    var f: (Int) -> Int = fn(x) -> x
    f = fn(x) -> x + 1000
    print(f(1))
    f = if true then fn(x) -> x + 2000 else fn(y) -> y end if
    print(f(1))
    var h = Handler("x", fn(v) -> v + 1)
    h = h with (run: fn(v) -> v + 2)
    print(h.run(1))
    h.run = fn(v) -> v + 3
    print(h.run(1))
    var slots: Array[(Int) -> Int] = array_new(2, fn(x) -> x)
    slots[0] = fn(x) -> x * 9
    print(slots[0](2))
    print(Opt().f(1))
    print(apply([1, 2]))
    print(h.run_with(fn(x) -> x * 2))
    let cell: Cell[Int] = Cell(1, fn(x) -> to_string(x + 1))
    print(cell.show(cell.value))
    let back = Cell(show: fn(x) -> x + "?", value: "q")
    print(back.show(back.value))
    print(each(["a", "b"], fn(x) -> x.length()))
    let made: List[(Int) -> Int] = [fn(x) -> x + n for n in [1, 2]]
    print(all_at(made, 1))
end func
"""

CONTEXTS_OUTPUT = """8
2
[11, 20]
[8, 14, 6]
1.5
2
6
7
3
8
2
1001
2001
3
4
18
101
[3, 6]
8
2
q?
[1, 1]
[2, 3]
"""


def test_expected_types_reach_lambdas_inside_what_makes_a_value() -> None:
    """Literals, branches, curried lambdas, assignments, updates and defaults."""
    _assert_parity(CONTEXTS, CONTEXTS_OUTPUT)


@pytest.mark.parametrize("backend", ["interpreter", "python", "js"])
def test_example_inputs_type_their_lambdas(tmp_path: Path, backend: str) -> None:
    if backend == "js" and not HAS_NODE:
        pytest.skip("Node.js not available")
    path = tmp_path / "contexts.geno"
    path.write_text(CONTEXTS, encoding="utf-8")
    suite = run_test_suite([path], backend=backend)
    assert (suite.total, suite.passed, suite.errors) == (7, 7, 0), suite.to_dict()


@pytest.mark.parametrize(
    "statement",
    [
        "let fs = [fn(x) -> x]",
        "let ops = {1: fn(x) -> x}",
        "let pair = (1, fn(x) -> x)",
        "let add = fn(a: Int) -> fn(b) -> a + b",
        "print(Some(fn(x) -> x))",
    ],
)
def test_a_lambda_inside_a_value_without_context_is_one_error(statement: str) -> None:
    [error] = _errors(_main(f"    {statement}\n"))
    assert error.error_code == ErrorCode.TYPE_GENERIC_INFERENCE


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (
            'let fs: List[(Int) -> Int] = [fn(x) -> x + "a"]',
            "Cannot apply '+' to Int and String",
        ),
        (
            "let fs: List[(Int) -> Int] = [fn(x) -> to_string(x)]",
            "declared type List[(Int) -> Int], but the value has type "
            "List[(Int) -> String]",
        ),
    ],
)
def test_a_lambda_inside_a_value_has_the_expected_types(
    statement: str, message: str
) -> None:
    [error] = _errors(_main(f"    {statement}\n"))
    assert message in error.message
