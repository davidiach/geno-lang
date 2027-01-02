"""The common type of literal elements and of branches, found part by part."""

from __future__ import annotations

from itertools import permutations

import pytest

from geno.api import check
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)


def _assert_parity(source: str, expected: str) -> None:
    outputs = {
        "interpreter": _interpreter_output(source),
        "python": _compiled_python_output(source),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_output(source)
    assert outputs == dict.fromkeys(outputs, expected)


def _main(body: str) -> str:
    return (
        "type Box[T] = Box(v: T)\nfunc main() -> Unit with io, mutation\n"
        + "".join(f"    {line}\n" for line in body.splitlines())
        + "end func\n"
    )


def _messages(body: str) -> list[str]:
    return [d.message for d in check(_main(body)).diagnostics]


JOINED = """type Box[T] = Box(v: T)
type Chain[T] = End | Link(head: T, rest: Chain[T])
type Shape = Dot | Line(len: Float)
func main() -> Unit with io, mutation
    let p: List[(Float, Float)] = [(0, 0.5), (1.5, 2)]
    print(p)
    let q = [(0, 0.5), (1.5, 2)]
    print(q)
    print({"a": (0, 0.5), "b": (1.5, 2)})
    print({(0, 0.5): 1, (1.5, 2): 2})
    print([[(0, 0.5)], [(1.5, 2)], []])
    print([Some((1, 0.5)), None, Some((1.5, 2))])
    print([Box(1), Box(2.5)])
    print([Ok(1), Err("x"), Ok(2.5)])
    print([Ok((1, 2.5)), Err("x"), Ok((1.5, 2))])
    print([Link(1, End), Link(2.5, End), End])
    print([(Box(1), 1), (Box(1.5), 2)])
    let a = (1, 2.5)
    let b = (1.5, 2)
    let ab = [a, b]
    print(ab)
    print(a)
    let c = if true then a else b end if
    print(c)
    let fs = [fn(x: Int) -> x, fn(x: Float) -> x]
    print(fs.map(fn(f) -> f(3)))
    print(fs[0](4))
    print([if true then 1 else 2 end if, 2.5])
    print([(if true then 1 else 2 end if, 2.5), (1.5, if false then 1 else 2 end if)])
    print([[1, 2], [2.5]])
    print([[Box(x) for x in [1, 2]], [Box(2.5)]])
    let big = {"a": [(1, 2.5)], "b": [(1.5, 2)]}
    print(big)
    for (x, y) in [(0, 0.5), (1.5, 2)] do
        print(x / 2 + y)
    end for
    let g = fn(up: Bool) do
        if up then
            return (1, 2.5)
        end if
        return (1.5, 2)
    end fn
    print(g(true))
    print(g(false))
    let h = fn(up: Bool) do
        if up then
            return Box(1)
        end if
        return Box(2.5)
    end fn
    print(h(true))
    print(if false then Box(1.5) else Box(1) end if)
    print([fn() -> Box(1), fn() -> Box(2.5)].map(fn(f) -> f()))
end func
"""

JOINED_OUTPUT = """[(0.0, 0.5), (1.5, 2.0)]
[(0.0, 0.5), (1.5, 2.0)]
{"a": (0.0, 0.5), "b": (1.5, 2.0)}
{(0.0, 0.5): 1, (1.5, 2.0): 2}
[[(0.0, 0.5)], [(1.5, 2.0)], []]
[Some(value: (1.0, 0.5)), None, Some(value: (1.5, 2.0))]
[Box(v: 1.0), Box(v: 2.5)]
[Ok(value: 1.0), Err(error: "x"), Ok(value: 2.5)]
[Ok(value: (1.0, 2.5)), Err(error: "x"), Ok(value: (1.5, 2.0))]
[Link(head: 1.0, rest: End), Link(head: 2.5, rest: End), End]
[(Box(v: 1.0), 1), (Box(v: 1.5), 2)]
[(1.0, 2.5), (1.5, 2.0)]
(1, 2.5)
(1.0, 2.5)
[3.0, 3.0]
4.0
[1.0, 2.5]
[(1.0, 2.5), (1.5, 2.0)]
[[1.0, 2.0], [2.5]]
[[Box(v: 1.0), Box(v: 2.0)], [Box(v: 2.5)]]
{"a": [(1.0, 2.5)], "b": [(1.5, 2.0)]}
0.5
2.75
(1.0, 2.5)
(1.5, 2.0)
Box(v: 1.0)
Box(v: 1.0)
[Box(v: 1.0), Box(v: 2.5)]
"""


def test_joined_values_are_floats_on_every_backend() -> None:
    _assert_parity(JOINED, JOINED_OUTPUT)


@pytest.mark.parametrize(
    ("elements", "type_"),
    [
        (["(0, 0.5)", "(1.5, 2)", "(3, 4)"], "List[(Float, Float)]"),
        (["[1]", "[2.5]", "[]"], "List[List[Float]]"),
        (["Some((1, 2.5))", "None", "Some((1.5, 2))"], "List[Option[(Float, Float)]]"),
        (["Box(1)", "Box(2.5)", "Box(3)"], "List[Box[Float]]"),
        (["(Box(1), 2)", "(Box(2), 1.5)"], "List[(Box[Int], Float)]"),
        (["fn(x: Int) -> x", "fn(x: Float) -> x"], "List[(Int) -> Float]"),
        (["(None, Box(1))", "(None, Box(2.5))"], "List[(Option[_], Box[Float])]"),
    ],
)
def test_the_common_type_does_not_depend_on_the_order(
    elements: list[str], type_: str
) -> None:
    """A wrong annotation makes the checker name the type it found."""
    for order in permutations(elements):
        [message] = _messages(f"let xs: Int = [{', '.join(order)}]")
        assert message.endswith(f"the value has type {type_}")
        if "_" not in type_:
            assert _messages(f"let xs: {type_} = [{', '.join(order)}]") == []


@pytest.mark.parametrize(
    "body",
    [
        # Each holds its value in place, so it keeps the type it has.
        "let b = Box(1)\nprint([b, Box(2.5)])",
        "let b = Box(1)\nprint({1: Box(2.5), 2: b})",
        "let b = Box(1)\nprint(if true then b else Box(2.5) end if)",
        "let b = Box(1)\nprint(match 1 with | 1 -> Box(2.5) | _ -> b end match)",
        "let b = Box(1)\n"
        "print(match 1 with | 1 -> Box(0) | 2 -> b | _ -> Box(2.5) end match)",
        "let a: Array[Int] = array_new(1, 0)\n"
        "let b: Array[Float] = array_new(1, 0.5)\n"
        "print((if true then a else b end if)[0])",
        "let b = Box(1)\n"
        "let f = fn(up: Bool) do\n"
        "    if up then\n"
        "        return b\n"
        "    end if\n"
        "    return Box(2.5)\n"
        "end fn",
    ],
)
def test_a_mutable_value_keeps_its_type(body: str) -> None:
    """A branch gave an `Array[Int]` the type `Array[Float]`, which stored 9.5 in it."""
    [message] = _messages(body)
    assert "type mismatch" in message or "Inconsistent return types" in message


def test_a_joined_function_takes_what_both_functions_take() -> None:
    """An Int function was called with a Float and divided it as one."""
    halves = "let f = fn(x: Int) -> x / 2\nlet g = fn(x: Float) -> x / 2\n"
    joined = halves + "let h = if true then f else g end if\n"
    [message] = _messages(joined + "print(h(2.5))")
    assert message == "Argument 1 type mismatch: expected Int, got Float"
    _assert_parity(_main(joined + "print(h(3))"), "1.0\n")


@pytest.mark.parametrize(
    ("literal", "message"),
    [
        ('[(1, 2), (1, "a")]', "expected (Int, Int), got (Int, String)"),
        ('[1, "a", 2.5]', "expected Float, got String"),
        ('{1: (1, 2.5), 2: (1.5, "a")}', "expected (Int, Float), got (Float, String)"),
    ],
)
def test_elements_without_a_common_type_are_still_named(
    literal: str, message: str
) -> None:
    [found] = _messages(f"let xs = {literal}")
    assert found.endswith(message)
