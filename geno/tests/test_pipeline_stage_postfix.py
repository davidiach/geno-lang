"""Pipeline stages: what one calls, and what follows it.

An index, field or `?` after a stage applies to its result (#138).
"""

from __future__ import annotations

import pytest

from geno import check
from geno.ast_nodes import FieldAccess, FunctionCall, IndexAccess, Pipeline
from geno.parser import parse
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

SOURCE = """
type Box = Box(x: Int)

func mk(n: Int) -> Box
    example 1 -> Box(1)
    return Box(n)
end func

func first_ok(xs: List[Int]) -> Result[Int, String]
    example [1] -> Ok(1)
    if length(xs) == 0 then
        return Err("empty")
    end if
    return Ok(xs[0])
end func

func doubled_first(xs: List[Int]) -> Result[Int, String]
    example [2] -> Ok(4)
    let n = xs |> first_ok(_)?
    return Ok(n * 2)
end func

func main() -> Unit
    let x = [1, 2] |> map(_, fn(n: Int) -> n + 1)[0]
    print(x)
    print(5 |> mk(_).x)
    let y = [3, 4] |> map(_, fn(n: Int) -> n * 2)[1] |> mk(_)
    print(y)
    print(doubled_first([3]))
    print(doubled_first([]))
    let z = [10] |> map(_, fn(n: Int) -> fn(k: Int) -> k + n)[0](5)
    print(z)
    return ()
end func
"""

EXPECTED = '2\n5\nBox(x: 8)\nOk(value: 6)\nErr(error: "empty")\n15\n'


def _value_of_first_let(source: str):
    main = parse(source).definitions[-1]
    return main.body[0].value


def test_trailing_index_wraps_the_pipeline() -> None:
    value = _value_of_first_let(
        "func main() -> Unit\n    let x = [1] |> map(_, fn(n: Int) -> n)[0]\nend func\n"
    )
    assert isinstance(value, IndexAccess)
    assert isinstance(value.target, Pipeline)


def test_trailing_field_then_next_stage() -> None:
    value = _value_of_first_let(
        "func main() -> Unit\n    let x = 5 |> mk(_).x |> show(_)\nend func\n"
    )
    assert isinstance(value, Pipeline)
    assert isinstance(value.initial, FieldAccess)
    assert isinstance(value.initial.target, Pipeline)
    assert len(value.stages) == 1


def test_call_after_stage_postfix_stays_attached() -> None:
    value = _value_of_first_let(
        "func main() -> Unit\n    let x = 1 |> make(_).handler()\nend func\n"
    )
    assert isinstance(value, FunctionCall)
    assert isinstance(value.function, FieldAccess)
    assert isinstance(value.function.target, Pipeline)


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_stage_postfix_runs_on_every_backend() -> None:
    _assert_expected_backend_outputs(
        label="pipeline stage postfix",
        context=SOURCE,
        expected=EXPECTED,
        interp_out=_interpreter_output(SOURCE),
        py_out=_compiled_python_output(SOURCE),
        js_out=_compiled_js_output(SOURCE),
    )


def test_selfhost_parser_applies_the_index(tmp_path) -> None:
    from geno.tests.test_cli import _run_selfhost_cli

    program = tmp_path / "p.geno"
    program.write_text(
        "func pair(n: Int) -> List[Int]\n"
        "    example 1 -> [1, 2]\n"
        "    return [n, n + 1]\n"
        "end func\n"
        "\n"
        "func adders(n: Int) -> List[(Int) -> Int]\n"
        "    example 1 -> [fn(k: Int) -> k + 1]\n"
        "    return [fn(k: Int) -> k + n]\n"
        "end func\n"
        "\n"
        "func main() -> Unit\n"
        "    let x: Int = 5 |> pair[1]\n"
        "    print(x)\n"
        "    let y: Int = 5 |> adders[0](1)\n"
        "    print(y)\n"
        "end func\n"
    )
    result = _run_selfhost_cli("run", str(program))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().splitlines()[-2:] == ["6", "6"]


CALLS = [
    pytest.param(
        """trait D
    func describe(self) -> String
end trait
type C = C(x: Int)
impl D for C
    func describe(self: C) -> String
        example C(1) -> "c"
        return "c"
    end func
end impl
func main() -> Unit
    print(C(1) |> describe(_))
end func
""",
        "c\n",
        id="trait_method",
    ),
    pytest.param(
        """@untested("t")
func add(x: Int, n: Int = 1) -> Int
    return x + n
end func
@untested("t")
func more(x: Int, n: Int = 10, m: Int = 0) -> Int
    return x + n + m
end func
func main() -> Unit
    print(5 |> add(_))
    print(5 |> add(2))
    print(5 |> more())
end func
""",
        "6\n7\n15\n",
        id="omitted_defaults",
    ),
    pytest.param(
        """trait D
    func describe(self) -> String
    func join(self, other: Self) -> String
end trait
trait N
    func scaled(self, by: Int) -> Int
end trait
type C = C(x: Int)
impl D for C
    func describe(self: C) -> String
        example C(1) -> "c1"
        return f"c{self.x}"
    end func
    func join(self: C, other: C) -> String
        example (C(1), C(2)) -> "c1 c2"
        return self.describe() + " " + other.describe()
    end func
end impl
impl N for C
    func scaled(self: C, by: Int) -> Int
        example (C(1), 2) -> 2
        return self.x * by
    end func
end impl
@untested("t")
func any_of[T: D](t: T) -> String
    return t |> describe()
end func
func main() -> Unit
    print(C(2) |> join(C(1), _))
    print(C(4) |> describe() |> replace("c", "x"))
    print(3 |> scaled(C(3), _))
    print(any_of(C(1)))
end func
""",
        "c1 c2\nx4\n9\nc1\n",
        id="trait_method_receivers",
    ),
    pytest.param(
        """func main() -> Unit
    print([1.5, 2.0] |> sum())
    print([1, 5, 2] |> max())
    print({"a": 1} |> length())
    print({"a": 1} |> is_empty())
    let r: Result[Int, String] = Ok(1)
    print(r |> unwrap())
    print(r |> unwrap_or(0))
    print("abc" |> contains("b"))
    print("abc" |> reverse() |> contains("cb"))
    print(Some(1.0) |> map(to_string))
    print((fn(x: Int) -> x + 1) |> map(Some(4), _))
    print(1 |> append([1.5], _))
end func
""",
        '3.5\nSome(value: 5)\n1\nfalse\n1\n1\ntrue\ntrue\nSome(value: "1.0")\n'
        "Some(value: 5)\n[1.5, 1.0]\n",
        id="overloads",
    ),
    pytest.param(
        """type User = User(name: String, age: Int)
func main() -> Unit
    print(3 |> range())
    print(3 |> range(0, _, 2))
    print([3, 1, 2] |> sort())
    print("h\u00e9\U0001f600" |> length())
    print(User("a", 1) |> json_encode())
    let u: Result[User, String] = "{\\"name\\": \\"b\\", \\"age\\": 2}" |> json_decode()
    print(u)
end func
""",
        '[0, 1, 2]\n[0, 2]\n[1, 2, 3]\n3\n{"name":"a","age":1}\n'
        'Ok(value: User(name: "b", age: 2))\n',
        id="builtins_with_their_own_call_rules",
    ),
    pytest.param(
        """type User = User(name: String, age: Float)
@untested("t")
func age_of(user: Result[User, String]) -> Float
    return user.unwrap_or(User("?", 0.0)).age
end func
func main() -> Unit
    let text = "{\\"name\\": \\"b\\", \\"age\\": 2}"
    print([text, "x"].map(fn(t) -> (t |> json_decode).unwrap_or(User("?", 0.0)).age))
    print([text] |> map(fn(t) -> t |> json_decode |> age_of))
    let named: Result[User, String] = (text |> json_decode()).map_err(fn(e) -> e + "!")
    print(named)
    print([1, 2].map(fn(n) -> [n] |> json_encode))
end func
""",
        '[2.0, 0.0]\n[2.0]\nOk(value: User(name: "b", age: 2.0))\n["[1]", "[2]"]\n',
        id="typed_json_checked_again_with_its_context",
    ),
    pytest.param(
        """trait Area
    func area(self: Self, scale: Float, extra: Float) -> Float
end trait
type Square = Square(side: Float)
impl Area for Square
    func area(self: Square, scale: Float, extra: Float) -> Float
        example (Square(1.0), 2.0, 1.0) -> 3.0
        return self.side * self.side * scale + extra
    end func
end impl
@untested("t")
func say(tag: String, value: Int) -> Int
    print(tag)
    return value
end func
func join(a: Int, b: Int, c: Int) -> String
    example (1, 2, 3) -> "1 2 3"
    return f"{a} {b} {c}"
end func
func half(x: Float, by: Float = 2.0, plus: Float = 0.0) -> Float
    example (1.0, 2.0, 0.0) -> 0.5
    return x / by + plus
end func
@untested("t")
func fill(v: Vec[Int], n: Int) -> Unit with mutation
    v.push(n)
end func
func main() -> Unit
    print(say("piped", 1) |> join(c: say("c", 3), a: _, b: say("b", 2)))
    print(1 |> join(2, b: 3, c: _))
    print(3 |> half(plus: 1))
    print(3 |> half(plus: 1.5, x: _,))
    print(Square(2.0) |> area(extra: 1, scale: 3))
    print(2 |> area(Square(3.0), extra: 0.5, scale: _))
    print([1, 2, 3] |> fold(initial: 0, reducer: fn(acc, x) -> acc + x))
    let v: Vec[Int] = vec_new()
    v |> fill(n: 7)
    v |> vec_push(item: 8)
    print(v |> vec_to_list())
    let c = 5
    print(1 |> join(b: 2, c:))
    print(1 |> join(b: 2 |> max(b: 4), c: 3))
end func
""",
        "piped\nc\nb\n1 2 3\n2 3 1\n2.5\n3.0\n13.0\n18.5\n6\n[7, 8]\n1 2 5\n1 4 3\n",
        id="named_arguments",
    ),
]


@pytest.mark.parametrize(("source", "expected"), CALLS)
def test_stage_is_a_call_with_the_piped_value(source: str, expected: str) -> None:
    """`x |> f(_, a)` calls trait methods and takes defaults as `f(x, a)` does."""
    outputs = {
        "interpreter": _interpreter_output(source),
        "python": _compiled_python_output(source),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_output(source)
    assert outputs == dict.fromkeys(outputs, expected)


STAGE_ERRORS = [
    pytest.param(
        """
@untested("t")
func add(x: Int, n: Int = 1) -> Int
    return x + n
end func

func main() -> Unit
    print(5 |> add(_, 1, 2))
end func
""",
        "Pipeline stage expects 1 to 2 arguments, got 3",
        id="too_many_arguments",
    ),
    pytest.param(
        """
trait D
    func show_it(self) -> Unit
end trait

type C = C(x: Int)

impl D for C
    func show_it(self: C) -> Unit with io
        example C(1) -> ()
        print(self.x)
        return ()
    end func
end impl

@untested("t")
func quiet(c: C) -> Unit with mutation
    c |> show_it()
end func
""",
        "Function 'quiet' performs undeclared effects: io",
        id="effect_of_the_impl",
    ),
    pytest.param(
        """
func main() -> Unit
    print(3 |> range(stop: 9))
end func
""",
        "Unknown parameter name: stop",
        id="unknown_name",
    ),
    pytest.param(
        """
func add(x: Int, n: Int) -> Int
    example (1, 2) -> 3
    return x + n
end func

func main() -> Unit
    print(3 |> add(x: 1))
end func
""",
        "Duplicate argument for parameter: x",
        id="name_of_the_piped_argument",
    ),
    pytest.param(
        """
@untested("t")
func hide(v: Vec[Int]) -> Unit with io
    v |> vec_push(item: 1)
end func
""",
        "Function 'hide' performs undeclared effects: mutation",
        id="write_with_a_named_argument",
    ),
    pytest.param(
        """
@untested("t")
func each(path: String, f: (String) -> Result[Bool, String] with io) -> Unit with fs
    let r = f |> fs_each_line(path: path, callback: _)
end func
""",
        "Function 'each' performs undeclared effects: io",
        id="effects_of_a_piped_callback",
    ),
    pytest.param(
        """
@untested("t")
func printer(prefix: String) -> (String) -> Result[Bool, String] with io
    return fn(line: String) do
        print(prefix + line)
        return Ok(true)
    end fn
end func

@untested("t")
func each(path: String) -> Unit with fs
    let r = "> " |> printer |> fs_each_line(path, _)
end func
""",
        "Function 'each' performs undeclared effects: io. Declared effects: fs. "
        "First use: 'io' from passing a function to 'fs_each_line'",
        id="effects_of_a_callback_an_earlier_stage_returns",
    ),
    pytest.param(
        """
func main() -> Unit
    let s = [[1]] |> set_from_list()
end func
""",
        "Set element type must be hashable, got List[Int]",
        id="unhashable_set",
    ),
    pytest.param(
        """
func main() -> Unit
    let known = mutable_map_new() |> mutable_map_contains([1])
end func
""",
        "MutableMap key type must be hashable, got List[Int]",
        id="unhashable_key",
    ),
    pytest.param(
        """
func main() -> Unit
    print(Some(1) |> length())
end func
""",
        "Pipeline type mismatch: function expects List[T], got Option[Int]",
        id="no_such_overload",
    ),
]


@pytest.mark.parametrize(("source", "message"), STAGE_ERRORS)
def test_stage_is_checked_as_a_call(source: str, message: str) -> None:
    result = check(source)
    assert any(message in diagnostic.message for diagnostic in result.diagnostics)
