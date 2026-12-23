"""A local named like a function hides it only after the local's declaration.

An initializer, and any code before the declaration, still reads the function
(docs/reference/runtime-semantics.md, "Bindings and closures"), and a local is
never chosen as a method (spec 7.5.1). Python and JavaScript both hide the
function in the whole scope of the local, so these programs crashed there.
"""

from __future__ import annotations

import pytest

from geno.api import RunConfig, check, run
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


# A function hides the builtin of its name only from the values its first
# parameter accepts (spec 7.5.1, step 2).

WRAPPER = """type W = W(n: Int)
@untested("t")
func length(w: W) -> Int
    return w.n * 100
end func
"""
SAME_NAMED_BUILTIN = [
    pytest.param(
        WRAPPER
        + """func main() -> Unit
    print("abc".length() + length("abc") + ("abc" |> length))
    print([1, 2].length() + length([1, 2]) + ([1, 2] |> length))
    print({"a": 1}.length() + length({"a": 1}) + ({"a": 1} |> length))
    print(W(1).length() + length(W(1)) + (W(1) |> length))
end func
""",
        "9\n6\n3\n300\n",
        id="method_call_and_stage",
    ),
    pytest.param(
        """type W = W(n: Int)
trait Sized
    func length(self) -> Int
    func trim(self) -> Int
end trait
impl Sized for W
    func length(self) -> Int
        example W(1) -> 100
        return self.n * 100
    end func
    func trim(self) -> Int
        example W(1) -> 1
        return self.n
    end func
end impl
func main() -> Unit
    print("abc".length() + length("abc") + ("abc" |> length))
    print(" a ".trim() + trim(" b ") + (" c " |> trim))
    print(W(1).length() + length(W(1)) + (W(2) |> trim))
end func
""",
        "9\nabc\n202\n",
        id="trait_method",
    ),
    pytest.param(
        """type W = W(n: Int)
@untested("t")
func sort(w: W) -> W
    return w
end func
@untested("t")
func replace(w: W, n: Int) -> W
    return W(n)
end func
@untested("t")
func print(w: W) -> Int
    return w.n
end func
@untested("t")
func to_string(w: W) -> String
    return "W"
end func
@untested("t")
func json_decode(w: W) -> Int
    return w.n
end func
@untested("t")
func ints(text: String) -> Result[List[Int], String]
    return json_decode(text)
end func
let trim = 7
func main() -> Unit
    print([2, 1].sort())
    print(sort([2, 1]))
    print([1, 2].sort(fn(a, b) -> b - a))
    print("a-b".replace(old: "-", new: "+"))
    print("a-b" |> replace("-", "+"))
    1.5.to_string().print()
    print(to_string(2) + to_string(W(1)) + f"{3}" + " x ".trim())
    print(ints("[1]"))
    print(W(4).print() + trim)
end func
""",
        "[1, 2]\n[1, 2]\n[2, 1]\na+b\na+b\n1.5\n2W3x\nOk(value: [1])\n11\n",
        id="builtins_with_forms_of_their_own",
    ),
    pytest.param(
        """type Box[T] = Box(items: List[T])
@untested("t")
func map[T](b: Box[T], f: (T) -> T) -> Box[T]
    return Box(map(b.items, f))
end func
@untested("t")
func reverse[T](b: Box[T]) -> List[T]
    let reverse = b.items
    return reverse.reverse()
end func
func main() -> Unit
    print(Box([1, 2]).map(fn(x) -> x + 1).items)
    print(map(Some(1), fn(x) -> x + 1))
    print(Box(["a", "b"]).reverse())
    for reverse in [[1, 2], [3]] do
        let f = fn() -> reverse.reverse()
        print(f())
    end for
end func
""",
        '[2, 3]\nSome(value: 2)\n["b", "a"]\n[2, 1]\n[3]\n',
        id="called_by_the_function_itself",
    ),
    pytest.param(
        {
            "Lib": WRAPPER.replace("type", "export type").replace(
                "@untested", "export @untested"
            )
            + """export @untested("t")
func total(xs: List[Int]) -> Int
    return length(xs) + "ab".length()
end func
""",
            "Main": """import Lib
@untested("t")
func concat(w: W, v: W) -> W
    return W(w.n + v.n)
end func
@untested("t")
func contains(w: W, n: Int) -> Bool
    return w.n == n
end func
func main() -> Unit
    print("abc".length() + length("abc") + ("abc" |> length))
    print(length(W(1)) + Lib.length(W(1)) + total([1]))
    let xs = [1] + [2]
    print(concat(xs, [3]))
    print(2 in xs)
    print(W(1).concat(W(2)).n)
end func
""",
        },
        "9\n203\n[1, 2, 3]\ntrue\n3\n",
        id="project",
    ),
    pytest.param(
        """type W = W(n: Int)
@untested("t")
func take(w: W, k: Int) -> Int
    return w.n * k
end func
@untested("t")
func replace(w: W, old: Int, new: Int) -> Int
    return w.n * old + new
end func
func main() -> Unit
    print(take([1, 2, 3], count: 2))
    print([1, 2, 3] |> take(count: 1))
    print("a-b" |> replace(old: "-", new: "+"))
    print("a-b" |> replace(_, new: "+", old: "-"))
    print(take(W(2), k: 3) + (W(2) |> replace(new: 1, old: 5)))
    print("ab" |> contains(substring: "b"))
end func
""",
        "[1, 2]\n[1]\na+b\na+b\n17\ntrue\n",
        id="named_arguments",
    ),
    pytest.param(
        """@untested("t")
func length(m: Map[String, Int]) -> Int
    return -1
end func
func main() -> Unit
    print({"a": 1}.length() + length({"a": 1}) + ({"a": 1} |> length))
    print({"a": "b"}.length())
end func
""",
        "-3\n1\n",
        id="function_that_accepts_the_receiver",
    ),
]


@pytest.mark.parametrize(("program", "expected"), SAME_NAMED_BUILTIN)
def test_a_function_hides_a_builtin_only_from_what_it_accepts(
    program: str | dict[str, str], expected: str
) -> None:
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, expected)


def test_arithmetic_calls_the_programs_own_length() -> None:
    """Compiled Python inlines the builtin's result in Int arithmetic."""
    outputs = _outputs("""@untested("t")
func length(s: String) -> Int
    return 100
end func
@untested("t")
func total(length: (List[Int]) -> Int, xs: List[Int]) -> Int
    return length(xs) + xs.length() - 1
end func
func main() -> Unit
    print(length("ab") + 1)
    print(length("ab") > 50)
    print(total(fn(xs) -> 10, [1, 2]))
end func
""")
    assert outputs == dict.fromkeys(outputs, "101\ntrue\n11\n")


def test_an_operator_ignores_a_local_named_like_its_builtin() -> None:
    outputs = _outputs("""@untested("t")
func joined(concat: List[Int]) -> List[Int]
    let more = fn(ys: List[Int]) -> concat + ys
    return concat + more([2])
end func
@untested("t")
func found(map_contains_key: Int, xs: List[Int]) -> Bool
    let first = 1 in xs
    let contains = 2
    let second = fn() -> contains in xs
    return first and second() and map_contains_key in {1: "a"}
end func
func main() -> Unit
    print(joined([1]))
    print([concat + [0] for concat in [[3], [4]]])
    print(found(1, [1, 2]))
end func
""")
    assert outputs == dict.fromkeys(outputs, "[1, 1, 2]\n[[3, 0], [4, 0]]\ntrue\n")


def _exports(function: str, result: str) -> str:
    return (
        f'export @untested("t")\nfunc {function}(n: Int) -> Int\n'
        f"    return {result}\nend func\n"
    )


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        pytest.param(
            {
                "Lib": _exports("reverse", "n"),
                "Other": _exports("reverse_g", "n + 100"),
                "Main": """import Lib
import Other
func main() -> Unit
    print(reverse(5) + Other.reverse_g(1000))
end func
""",
            },
            "1105\n",
            id="two_imports",
        ),
        pytest.param(
            {
                "Lib": _exports("max_g", "n"),
                "Main": """import Lib
@untested("t")
func max(n: Int) -> Int
    return n + 100
end func
func main() -> Unit
    print(max(5) + Lib.max_g(1000))
end func
""",
            },
            "1105\n",
            id="own_function_and_import",
        ),
        pytest.param(
            {
                "Lib": _exports("max_g", "n"),
                "Main": """import Lib
let max = 5
func main() -> Unit
    print(max + Lib.max_g(1000))
end func
""",
            },
            "1005\n",
            id="own_constant_and_import",
        ),
        pytest.param(
            {
                "Lib": _exports("length", "n"),
                "Main": """import Lib
func main() -> Unit
    let length_g = 7
    print([1].length() + length_g + Lib.length(1000))
end func
""",
            },
            "1008\n",
            id="own_local_and_import_that_hides_a_builtin",
        ),
    ],
)
def test_a_name_and_an_import_spelled_like_its_host_name(
    program: dict[str, str], expected: str
) -> None:
    """`max` compiles to `max_g`: an import of that name stays reachable."""
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, expected)


def test_a_same_named_builtin_keeps_its_effects_and_capability() -> None:
    source = """type W = W(n: Int)
@untested("t")
func fs_read_text(w: W) -> Int
    return w.n
end func
@untested("t")
func quiet(path: String) -> Bool with clock
    return path.fs_read_text().is_ok()
end func
func main() -> Unit with io, fs, clock
    print("/dev/null".fs_read_text())
end func
"""
    (error,) = check(source).diagnostics
    assert error.message.startswith("Function 'quiet' performs undeclared effects: fs")

    denied = "Capability denied: 'fs_read_text' requires the 'fs' capability"
    source = source.replace("with clock", "with clock, fs")
    result = run(source, config=RunConfig(capabilities={"print"}))
    assert denied in result.diagnostics[0].message
    with pytest.raises(RuntimeError, match=denied):
        _compiled_python_output(source)
    if HAS_NODE:
        with pytest.raises(RuntimeError, match=denied):
            _compiled_js_output(source)


def test_a_call_no_function_of_the_name_accepts_is_rejected() -> None:
    source = WRAPPER + "func main() -> Unit\n    print({})\nend func\n"
    for call, message in {
        "length(3)": "Argument 1 type mismatch: expected W, got Int",
        "3.length()": "Type Int has no method 'length'",
        "3 |> length": "Pipeline type mismatch: function expects W, got Int",
    }.items():
        (error,) = check(source.format(call)).diagnostics
        assert error.message.startswith(message)


def test_an_unknown_name_is_reported_for_the_function_the_call_means() -> None:
    source = """type W = W(n: Int)
@untested("t")
func take(w: W, k: Int) -> Int
    return w.n * k
end func
func main() -> Unit
    print(take({}, cnt: 2))
end func
"""
    for argument, names in {"W(1)": "w, k", "[1]": "list, count"}.items():
        error = check(source.format(argument)).diagnostics[0]
        assert error.message == (
            f"Unknown parameter name: cnt. The parameters are {names}"
        )
