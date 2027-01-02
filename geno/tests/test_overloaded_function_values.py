"""A builtin that names several functions, used as a function value (spec 7.6).

The function type that its place expects says which one it is, as the first
argument does in a call.
"""

from __future__ import annotations

import pytest

from geno.api import check
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_js_project_output,
    _compiled_python_output,
    _compiled_python_project_output,
    _interpreter_output,
    _interpreter_project_output,
)


def _assert_parity(source: str, expected: str) -> None:
    outputs = {
        "interpreter": _interpreter_output(source),
        "python": _compiled_python_output(source),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_output(source)
    assert outputs == dict.fromkeys(outputs, expected)


# The function type, the builtin, its arguments and the result.
OVERLOADS = [
    ("(List[Int]) -> Int", "length", "[1, 2]", "2"),
    ("(String) -> Int", "length", '"héé😀"', "4"),
    ("(Bytes) -> Int", "length", 'bytes_from_utf8("é")', "2"),
    ("(Array[Int]) -> Int", "length", "array_new(3, 0)", "3"),
    ("(Vec[Int]) -> Int", "length", "vec_from_list([1])", "1"),
    ("(Set[Int]) -> Int", "length", "set_from_list([1, 1])", "1"),
    ("(Map[String, Int]) -> Int", "length", '{"a": 1}', "1"),
    ("(MutableMap[String, Int]) -> Int", "length", "mutable_map_new()", "0"),
    ("(String) -> Bool", "is_empty", '""', "true"),
    ("(Map[String, Int]) -> Bool", "is_empty", '{"a": 1}', "false"),
    ("(Set[Int]) -> Bool", "is_empty", "set_new()", "true"),
    ("(String, String) -> Bool", "contains", '"abc", "bc"', "true"),
    ("(Set[Int], Int) -> Bool", "contains", "set_from_list([1]), 2", "false"),
    ("(String) -> String", "reverse", '"abc"', "cba"),
    ("(List[Int]) -> List[Int]", "reverse", "[1, 2]", "[2, 1]"),
    (
        "(Bytes, Int, Int) -> Bytes",
        "slice",
        'bytes_from_utf8("abc"), 1, 2',
        "Bytes(62)",
    ),
    ("(List[Int]) -> Int", "sum", "[1, 2]", "3"),
    ("(List[Float]) -> Float", "sum", "[1, 2]", "3.0"),
    ("(Float, Float) -> Float", "max", "1, 2", "2.0"),
    ("(List[Float]) -> Option[Float]", "max", "[1, 2]", "Some(value: 2.0)"),
    ("(List[Int]) -> Option[Int]", "min", "[3, 2]", "Some(value: 2)"),
    ("(List[Float]) -> List[Float]", "sort", "[2, 1]", "[1.0, 2.0]"),
    ("(Int) -> List[Int]", "range", "2", "[0, 1]"),
    ("(Int, Int) -> List[Int]", "range", "1, 3", "[1, 2]"),
    ("(Int, Int, Int) -> List[Int]", "range", "0, 5, 2", "[0, 2, 4]"),
    ("(Result[Int, String]) -> Int", "unwrap", "Ok(3)", "3"),
    ("(Result[Float, String], Float) -> Float", "unwrap_or", 'Err("x"), 3', "3.0"),
    (
        "(Option[Int], (Int) -> Float) -> Option[Float]",
        "map",
        "Some(1), fn(n) -> n",
        "",
    ),
]


def test_the_expected_function_type_chooses_the_overload() -> None:
    lines, expected = [], []
    for index, (type_, name, arguments, result) in enumerate(OVERLOADS):
        lines.append(f"let f{index}: {type_} = {name}")
        lines.append(f"print(f{index}({arguments}))")
        expected.append(result or "Some(value: 1.0)")
    body = "".join(f"    {line}\n" for line in lines)
    _assert_parity(
        f"func main() -> Unit with io, mutation\n{body}end func\n",
        "".join(f"{line}\n" for line in expected),
    )


PLACES = """func apply[A, B](f: (A) -> B, x: A) -> B
    example fn(x: Int) -> x + 1, 1 -> 2
    return f(x)
end func
func lengths(xs: List[String]) -> List[Int]
    example ["ab"] -> [2]
    return xs.map(length)
end func
@untested("gives a function")
func measure() -> (Bytes) -> Int
    return length
end func
func shadowed(reverse: (String) -> String) -> List[String]
    example fn(s) -> s + "!" -> ["ab!"]
    return ["ab"].map(reverse)
end func
func main() -> Unit with io
    print(["a", "bcd"].map(length))
    print(lengths(["abc"]))
    print(["ab", "c"] |> map(length))
    print([[3, 1]].map(sort))
    print([[1.5, 2], []].map(sum))
    print(["abc", "b"].sort_by(length))
    print(Some("abc").map(length))
    print((apply(length, "abc"), apply(length, [1]), apply(length, [])))
    print((apply(sum, [1.5, 2.5]), apply(sum, [1, 2])))
    print((apply(reverse, "abc"), apply(sort, [2.5, 1.5])))
    let all: List[(String) -> Int] = [length, fn(s) -> 0]
    print(all.map(fn(f) -> f("four")))
    let wide: (List[Int]) -> Float = sum
    print(wide([1, 2]))
    print(measure()(bytes_from_utf8("é")))
    print(shadowed(reverse))
end func
"""


def test_an_overloaded_builtin_is_chosen_wherever_its_type_is_known() -> None:
    _assert_parity(
        PLACES,
        '[1, 3]\n[3]\n[2, 1]\n[[1, 3]]\n[3.5, 0.0]\n["b", "abc"]\nSome(value: 3)\n'
        '(3, 1, 0)\n(4.0, 3)\n("cba", [1.5, 2.5])\n[4, 0]\n3.0\n2\n["ba"]\n',
    )


OWN_NAMES = """type P = P(n: Int)
trait Total
    func sum(self) -> Int
end trait
impl Total for P
    func sum(self) -> Int
        example P(1) -> 100
        return self.n + 99
    end func
end impl
func length(p: P) -> Int
    example P(3) -> 3
    return p.n
end func
func main() -> Unit with io
    print((["abc"].map(length), [P(5)].map(length)))
    print(([P(1)].map(sum), [[1, 2]].map(sum), [[1.5, 2]].map(sum)))
end func
"""


def test_a_function_or_trait_method_of_the_same_name_keeps_its_meaning() -> None:
    _assert_parity(OWN_NAMES, "([3], [5])\n([100], [3], [3.5])\n")


def test_a_module_chooses_beside_a_function_that_it_imports() -> None:
    library = """type P = P(n: Int)
export func length(n: Bool) -> Int
    example true -> 1
    return if n then 1 else 0 end if
end func
export func both(words: List[String]) -> List[Int]
    example ["ab"] -> [2]
    return words.map(length)
end func
"""
    main = """import Lib (both, length)
func main() -> Unit with io
    print(both(["abc"]))
    print((["abcd"].map(length), [true].map(length)))
end func
"""
    outputs = {
        "interpreter": _interpreter_project_output(main, {"Lib": library}),
        "python": _compiled_python_project_output(main, {"Lib": library}),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_project_output(main, {"Lib": library})
    assert outputs == dict.fromkeys(outputs, "[3]\n([4], [1])\n")


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("print([1].map(length))", "expected (Int) -> Int, got (List[T]) -> Int"),
        ("let f: (String) -> String = length", "has type (String) -> Int"),
        ("let f: (String, Int) -> Int = length", "has type (List[T]) -> Int"),
        ("print([[1]].map(contains))", "got (List[T], T) -> Bool"),
        ("let f: (Set[Int], Int) -> Unit = add", "-> Unit with mutation"),
    ],
)
def test_a_type_that_no_overload_has_is_one_error(statement: str, message: str) -> None:
    (error,) = check(f"func main() -> Unit\n    {statement}\nend func\n").diagnostics
    assert message in error.message
