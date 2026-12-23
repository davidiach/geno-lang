"""A local named like a function hides it only after the local's declaration.

An initializer, and any code before the declaration, still reads the function
(docs/reference/runtime-semantics.md, "Bindings and closures"), and a local is
never chosen as a method (spec 7.5.1). Python and JavaScript both hide the
function in the whole scope of the local, so these programs crashed there.
"""

from __future__ import annotations

import pytest

from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_js_project_output,
    _compiled_python_output,
    _compiled_python_project_output,
    _interpreter_output,
    _interpreter_project_output,
)


def _outputs(program: str | dict[str, str]) -> dict[str, str]:
    """What *program*, one file or a project with a Main, prints on each backend."""
    if isinstance(program, str):
        outputs = {
            "interpreter": _interpreter_output(program),
            "python": _compiled_python_output(program),
        }
        if HAS_NODE:
            outputs["javascript"] = _compiled_js_output(program)
        return outputs
    modules = dict(program)
    main = modules.pop("Main")
    outputs = {
        "interpreter": _interpreter_project_output(main, modules),
        "python": _compiled_python_project_output(main, modules),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_project_output(main, modules)
    return outputs


FUNCTION_BEFORE_LOCAL = [
    pytest.param(
        """func main() -> Unit
    let sum = [1, 2].sum()
    print(sum)
end func
""",
        "3\n",
        id="builtin_method_in_initializer",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    let area = area(3)
    print(area)
end func
""",
        "9\n",
        id="function_in_initializer",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    var area = 3.area()
    print(area)
    area = area + 1
    print(area)
end func
""",
        "9\n10\n",
        id="var_from_method",
    ),
    pytest.param(
        """trait S
    func size(self) -> Int
end trait
type X = X(a: Int)
impl S for X
    func size(self) -> Int
        example X(1) -> 1
        return self.a
    end func
end impl
func main() -> Unit
    let x = X(4)
    let size = x.size()
    print(size)
end func
""",
        "4\n",
        id="trait_method_in_initializer",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    print(area(2))
    let area = 5
    print(area)
end func
""",
        "4\n5\n",
        id="call_before_the_local",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    if true then
        let area = area(2)
        print(area)
    end if
    let f = fn(x: Int) do
        let area = area(x)
        return area
    end fn
    print(f(3))
    for i: Int in [4] do
        let area = area(i)
        print(area)
    end for
    match Some(5) with
        | Some(n) ->
            let area = area(n)
            print(area)
        | None -> print(0)
    end match
    print(area(2))
end func
""",
        "4\n9\n16\n25\n4\n",
        id="nested_blocks_and_lambda",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    for area in [1, 2] do
        print(area)
    end for
    print(area(3))
end func
""",
        "1\n2\n9\n",
        id="loop_variable",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    match Some(7) with
        | Some(area) -> print(area)
        | None -> print(0)
    end match
    print(area(3))
end func
""",
        "7\n9\n",
        id="pattern_variable",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    let (area, b) = (area(3), 1)
    print(f"{area} {b}")
    if true then
        let (area, b) = (4, 2)
        print(f"{area} {b}")
    end if
end func
""",
        "9 1\n4 2\n",
        id="destructured",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
func main() -> Unit
    var fs: List[() -> Int] = []
    for i in [1, 2] do
        let area = area(i)
        fs = append(fs, fn() -> area)
    end for
    print([f() for f in fs])
end func
""",
        "[1, 4]\n",
        id="captured_in_a_loop",
    ),
    pytest.param(
        """func main() -> Unit
    let length = length([1, 2, 3])
    print(length)
    let n = "abc".length()
    print(n)
end func
""",
        "3\n3\n",
        id="builtin_call",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
@untested("t")
func g(area: Int = area(3)) -> Int
    return area
end func
func main() -> Unit
    print(g())
    print(g(2))
end func
""",
        "9\n2\n",
        id="parameter_default",
    ),
    pytest.param(
        """@untested("t")
func area(x: Int) -> Int
    return x * x
end func
@untested("t")
func g(x: Int) -> Int
    ensures result == area(x)
    let area = area(x)
    return area
end func
func main() -> Unit
    print(g(3))
end func
""",
        "9\n",
        id="ensures_clause",
    ),
]

METHOD_PAST_LOCAL = [
    pytest.param(
        """type X = X(a: Int)
func size(x: X) -> Int
    example X(1) -> 1
    return x.a
end func
func main() -> Unit
    let size = fn(x: X) -> 99
    print(X(4).size())
end func
""",
        "4\n",
        id="function_value_local",
    ),
    pytest.param(
        """trait S
    func size(self) -> Int
end trait
type X = X(a: Int)
impl S for X
    func size(self) -> Int
        example X(1) -> 1
        return self.a
    end func
end impl
func main() -> Unit
    let size = fn(x: X) -> 99
    print(X(4).size())
    print(size(X(4)))
end func
""",
        "4\n99\n",
        id="trait_method",
    ),
    pytest.param(
        """func f(sort: Bool, xs: List[Int]) -> List[Int]
    example true, [2, 1] -> [1, 2]
    if sort then
        return xs.sort()
    end if
    return xs
end func
func main() -> Unit
    print(f(true, [2, 1]))
end func
""",
        "[1, 2]\n",
        id="parameter",
    ),
    pytest.param(
        """func main() -> Unit
    let sum = [1, 2].sum()
    print(sum)
    print([3, 4].sum())
end func
""",
        "3\n7\n",
        id="builtin_twice",
    ),
    pytest.param(
        """type X = X(a: Int)
func size(x: X) -> Int
    example X(1) -> 1
    return x.a
end func
func main() -> Unit
    let size = X(3).size()
    print(size)
    print(X(4).size())
end func
""",
        "3\n4\n",
        id="function_twice",
    ),
    pytest.param(
        """func main() -> Unit
    let f = fn(map: Int, xs: List[Int]) -> xs.map(fn(x: Int) -> x + map)
    print(f(1, [1, 2]))
    let g = fn(length: Int, s: String) do
        return s.length() + length
    end fn
    print(g(3, "ab"))
end func
""",
        "[2, 3]\n5\n",
        id="lambda_parameter",
    ),
    pytest.param(
        """func main() -> Unit
    print([sum.sum() for sum in [[1, 2], [3, 4]]])
end func
""",
        "[3, 7]\n",
        id="comprehension_variable",
    ),
    pytest.param(
        """@untested("t")
func add(x: Int, n: Int = 1) -> Int
    return x + n
end func
func main() -> Unit
    let add = 10
    print(add.add())
    print(add.add(n: 15))
end func
""",
        "11\n25\n",
        id="named_and_default_arguments",
    ),
    pytest.param(
        """@untested("t")
func pick[T](x: T, y: T) -> T
    return y
end func
func main() -> Unit
    let pick = 1
    print(pick.pick(2))
    print("a".pick("b"))
end func
""",
        "2\nb\n",
        id="generic_function",
    ),
    pytest.param(
        """@untested("t")
func tot(n: Int) -> Int
    if n == 0 then
        return 0
    end if
    let tot = (n - 1).tot()
    return tot + n
end func
func main() -> Unit
    print(3.tot())
end func
""",
        "6\n",
        id="recursion",
    ),
    pytest.param(
        """func main() -> Unit
    let f = fn(xs: List[Int]) -> xs.sum()
    let sum = 5
    print(f([1, 2]))
    print(sum)
end func
""",
        "3\n5\n",
        id="local_after_a_closure",
    ),
    pytest.param(
        """func main() -> Unit
    let option_map = 3
    print(map(Some(option_map), fn(x: Int) -> x + 1))
end func
""",
        "Some(value: 4)\n",
        id="overloaded_free_call",
    ),
    pytest.param(
        """func main() -> Unit
    let map_get_or = 3
    let m = {"a": map_get_or}
    print(m.get("b", 0))
end func
""",
        "0\n",
        id="map_get_with_default",
    ),
    pytest.param(
        {
            "Lib": """type X = X(a: Int)
func size(x: X) -> Int
    example X(1) -> 1
    return x.a
end func
""",
            "Main": """import Lib
func main() -> Unit
    let size = X(4).size()
    print(size)
    let map = [1].map(fn(x: Int) -> x + 1)
    print(map)
    let g = fn(size: Int) -> X(size).size()
    print(g(99))
end func
""",
        },
        "4\n[2]\n99\n",
        id="imported_function",
    ),
]


@pytest.mark.parametrize(("program", "expected"), FUNCTION_BEFORE_LOCAL)
def test_function_is_read_before_the_local_hides_it(
    program: str | dict[str, str], expected: str
) -> None:
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, expected)


@pytest.mark.parametrize(("program", "expected"), METHOD_PAST_LOCAL)
def test_method_call_ignores_a_local_of_its_name(
    program: str | dict[str, str], expected: str
) -> None:
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, expected)
