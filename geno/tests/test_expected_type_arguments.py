"""The expected type names the type arguments of constructor and generic calls."""

from __future__ import annotations

import pytest

from geno.tests.test_common_types import _assert_parity, _messages

MADE = """type Box[T] = Box(v: T)
type Chain[T] = End | Link(head: T, rest: Chain[T])
func wrap[T](x: T) -> Box[T]
    example 1 -> Box(1)
    return Box(x)
end func
func first[T](a: Box[T], b: Box[T]) -> T
    example Box(1), Box(2) -> 1
    return a.v
end func
func total(v: Vec[Float]) -> Float
    example vec_from_list([1, 2]) -> 3
    return vec_to_list(v).sum()
end func
func main() -> Unit with io, mutation
    let n = 3
    let a: Array[Float] = array_new(3, 0)
    print(a)
    let v: Vec[Float] = vec_from_list([1, 2])
    print(v)
    let s: Set[Float] = set_from_list([1, 2])
    print(s)
    let c: Chain[Float] = Link(1, Link(2.5, End))
    print(c)
    let d: Chain[Float] = Link(1, Link(2, Link(n, End)))
    print(d)
    let b: Box[Float] = Box(1)
    print(b)
    let w: Box[Float] = wrap(n)
    print(w)
    let vv: Vec[Vec[Float]] = vec_from_list([vec_from_list([1]), vec_from_list([2.5])])
    print(vv)
    let bb: Box[Box[Float]] = wrap(wrap(1))
    print(bb)
    print(total(vec_from_list([1, 2])))
    print(vec_from_list([1, 2]) |> total)
    let pv: Vec[Float] = [1, 2] |> vec_from_list
    print(pv)
    let pw: Box[Box[Float]] = Box(1) |> wrap
    print(pw)
    let pw2: Box[Box[Float]] = 1 |> wrap |> wrap
    print(pw2)
    let ff: Float = first(Box(1), Box(2.5))
    print(ff)
    let ints = [1, 2]
    let vi: Vec[Float] = vec_from_list(ints)
    print(vi)
    print(ints)
    var e: Array[Float] = array_new(1, 0.5)
    e = array_new(2, 1)
    print(e)
    let m: Map[String, Box[Float]] = {"a": Box(1), "b": Box(2.5)}
    print(m)
    let o: Option[Array[Float]] = if true then Some(array_new(1, n)) else None end if
    print(o)
    let xs: List[Box[Float]] = [Box(i) for i in [1, 2]]
    print(xs)
    let mk: () -> Box[Float] = fn() -> Box(1)
    print(mk())
    let mm: Vec[Float] = vec_from_list([1, 2].map(fn(x) -> x * 2))
    print(mm)
end func
"""

MADE_OUTPUT = """Array([0.0, 0.0, 0.0])
Vec([1.0, 2.0])
Set({1.0, 2.0})
Link(head: 1.0, rest: Link(head: 2.5, rest: End))
Link(head: 1.0, rest: Link(head: 2.0, rest: Link(head: 3.0, rest: End)))
Box(v: 1.0)
Box(v: 3.0)
Vec([Vec([1.0]), Vec([2.5])])
Box(v: Box(v: 1.0))
3.0
3.0
Vec([1.0, 2.0])
Box(v: Box(v: 1.0))
Box(v: Box(v: 1.0))
1.0
Vec([1.0, 2.0])
[1, 2]
Array([1.0, 1.0])
{"a": Box(v: 1.0), "b": Box(v: 2.5)}
Some(value: Array([3.0]))
[Box(v: 1.0), Box(v: 2.0)]
Box(v: 1.0)
Vec([2.0, 4.0])
"""


def test_a_call_makes_the_type_its_place_expects() -> None:
    """`Box(1)` was a `Box[Int]` even where a `Box[Float]` was declared."""
    _assert_parity(MADE, MADE_OUTPUT)


def test_the_arguments_decide_where_they_fit() -> None:
    """A widened result does not change what the call computes."""
    _assert_parity(
        """func halves[T: Num](v: Vec[T]) -> List[T]
    example vec_from_list([2, 5]) -> [1, 2]
    return vec_to_list(v).map(fn(x: T) -> x / 2)
end func

func main() -> Unit with io
    let xs: List[Float] = halves(vec_from_list([1, 3]))
    print(xs)
end func
""",
        "[0.0, 1.0]\n",
    )


@pytest.mark.parametrize(
    "body",
    [
        "let ints = Box(1)\nlet b: Box[Float] = ints",
        "let ints = Box(1)\nlet b: Box[Box[Float]] = Box(ints)",
        "let ints = vec_from_list([1])\nlet v: Vec[Float] = ints",
        "let ints = vec_from_list([1])\nlet v: Vec[Vec[Float]] = vec_from_list([ints])",
        'let v: Vec[Float] = vec_from_list(["a"])',
        "let b: Box[Int] = Box(1.5)",
        "let b: Box[(Float) -> Float] = Box(fn(x: Int) -> x)",
        "let p: (Int, Int) = (1, 2, 3)",
    ],
)
def test_a_value_that_exists_keeps_its_type(body: str) -> None:
    [message] = _messages(body)
    assert message.startswith("Type mismatch in 'let ")


def test_a_call_keeps_its_meaning_where_an_argument_could_change_type() -> None:
    """`length` of a `Vec[Int]` is the builtin's, whatever the program defines."""
    _assert_parity(
        """func length(v: Vec[Float]) -> Int
    example vec_from_list([1.0]) -> 99
    return 99
end func

func main() -> Unit with io
    let floats: Vec[Float] = vec_from_list([1, 2])
    print(length(floats))
    print(length(vec_from_list([1, 2])))
end func
""",
        "99\n2\n",
    )
