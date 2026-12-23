"""``await`` works in every sub-expression of an async function.

The compilers wrap some expressions in a lambda or an arrow function, where an
``await`` of the enclosing function is not valid.
"""

from __future__ import annotations

import pytest

from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

PROGRAMS = [
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
@untested("t")
func h(x: Int, y: Int) -> Int
    return x * y
end func
func main() -> Unit
    print(3 |> h(_, await g(2)))
end func
""",
        "9\n",
        id="pipeline_stage_argument",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
func main() -> Unit
    print([await g(x) for x in [1, 2] if x > 1])
end func
""",
        "[3]\n",
        id="comprehension_element",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
async func big(x: Int) -> Bool
    return x > 1
end func
async func xs() -> List[Int]
    return [1, 2]
end func
func main() -> Unit
    print([await g(x) for x in [1, 2]])
    print([x for x in [1, 2] if await big(x)])
    print([[await g(x + y) for x in [0, 1]] for y in [1, 2]])
    print([x + 1 for x in await xs()])
end func
""",
        "[2, 3]\n[2]\n[[2, 3], [3, 4]]\n[2, 3]\n",
        id="comprehension_parts",
    ),
    pytest.param(
        # Python 3.10 rejects an async comprehension in one that is not.
        """async func g(x: Int) -> Int
    return x + 1
end func
func main() -> Unit
    let ys = [1, 2]
    print([[[await g(x + y + z) for x in [0, 1]] for y in ys] for z in ys])
    print([y for y in ys if [await g(x) for x in [y]].contains(3)])
    print([y in [z for z in [1, 3] if (await g(z)) > 2] for y in ys])
end func
""",
        "[[[3, 4], [4, 5]], [[4, 5], [5, 6]]]\n[2]\n[false, false]\n",
        id="nested_comprehensions",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
@untested("t")
func h(x: Int, y: Int) -> Int
    return x * y
end func
async func run(n: Int) -> Int
    let r = n |> h(_, await g(1)) |> h(_, (await g(3)) + 1)
    return r
end func
func main() -> Unit
    print(await run(4))
end func
""",
        "40\n",
        id="pipeline_chain",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
@untested("t")
func pick(a: Async[Int], n: Int) -> Async[Int]
    return a
end func
func main() -> Unit
    let a = g(1) |> pick(_, await g(1))
    print(await a)
    let ys = [g(x) for x in [1, 2] if (await g(x)) > 2]
    print(await ys[0])
end func
""",
        "2\n3\n",
        id="async_values_are_not_awaited",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
func main() -> Unit
    print([1, 2] |> map(_, fn(x: Int) -> x + 3))
    let n = await g(2)
    print([1, 2] |> fold(_, await g(2), fn(a: Int, b: Int) -> a + b))
end func
""",
        "[4, 5]\n6\n",
        id="builtin_stage",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
@untested("t")
func h(x: Int, y: Int) -> Int
    return x * y
end func
func main() -> Unit
    let o = Some(2)
    let r = match o with
        | Some(n) -> n |> h(_, await g(n))
        | None -> 0
    end match
    print(r)
end func
""",
        "6\n",
        id="stage_in_a_match_arm",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
@untested("t")
func h(x: Int, y: Int) -> Int
    return x * y
end func
async func run(n: Int) -> Int
    ensures result > 0
    return n |> h(_, await g(n))
end func
async func try_it(n: Int) -> Result[List[Int], String]
    let r: Result[Int, String] = Ok(await g(n))
    return Ok([r? for i in [1]])
end func
func main() -> Unit
    print(await run(2))
    print((await try_it(1)).unwrap_or([]))
end func
""",
        "6\n[2]\n",
        id="propagation_beside_await",
    ),
    pytest.param(
        """type P = P(x: Int, y: Int)
async func g(x: Int) -> Int
    return x + 1
end func
async func xs() -> List[Int]
    return [1, 2, 2]
end func
async func m() -> Map[String, Int]
    return {"a": 3}
end func
async func mk() -> P
    return P(1, 5)
end func
func main() -> Unit
    print((await mk()) with (x: await g(1)))
    print(list_group_by(await xs(), to_string))
    print(map_map_values(await m(), to_string))
    let r = match (await xs()).length() with
        | 3 -> if_yes(await g(1))
        | _ -> "no"
    end match
    print(r)
    print([float_of(await g(0)) + 0.5 for x in [1]])
end func
func float_of(x: Int) -> Float
    example 1 -> 1.0
    return x * 1.0
end func
func if_yes(x: Int) -> String
    example 1 -> "yes"
    return "yes"
end func
""",
        'P(x: 2, y: 5)\n[("1", [1]), ("2", [2, 2])]\n{"a": "3"}\nyes\n[1.5]\n',
        id="with_update_and_fast_paths",
    ),
    pytest.param(
        """async func g(x: Int) -> Int
    return x + 1
end func
@untested("t")
func h(x: Int, y: Int) -> List[Int]
    return [x * y]
end func
func main() -> Unit
    print([x for x in 2 |> h(_, await g(2))])
    print([x + 1 for x in [1, 2].length() |> h(_, await g(2))])
end func
""",
        "[6]\n[7]\n",
        id="stage_in_a_comprehension_iterable",
    ),
    pytest.param(
        """async func adder(n: Int) -> (Int) -> Int
    print(f"adder {n}")
    return fn(x: Int) -> x + n
end func
async func lists() -> (Int) -> List[Int]
    return fn(x: Int) -> [x, x + 1]
end func
async func both() -> List[(Int, Int) -> Int]
    return [fn(x: Int, y: Int) -> x * y, fn(x: Int, y: Int) -> x - y]
end func
@untested("prints")
func first() -> Int
    print("first")
    return 1
end func
async func run() -> Int
    let a = first() |> (await adder(2)) |> ((await both())[1])(10, _)
    return a |> (await adder(5))
end func
func main() -> Unit
    print(await run())
    print([x for x in 3 |> ((await both())[0])(_, 2) |> (await lists())])
end func
""",
        "first\nadder 2\nadder 5\n12\n[6, 7]\n",
        id="stage_function",
    ),
]


@pytest.mark.parametrize(("source", "expected"), PROGRAMS)
def test_await_inside_an_expression(source: str, expected: str) -> None:
    outputs = {
        "interpreter": _interpreter_output(source),
        "python": _compiled_python_output(source),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_output(source)
    assert outputs == dict.fromkeys(outputs, expected)
